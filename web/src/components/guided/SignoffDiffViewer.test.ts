import { act, createElement } from 'react';
import { afterEach, assert, beforeEach, describe, expect, test, vi } from 'vitest';
import { ApiError, BatonApiClient, type RunDiffFile, type RunDiffLine, type RunDiffMilestone, type RunDiffResponse } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, findAncestor, memoryStorage, mount, propsOf, TestDocument, TestElement, unmountAll } from '../../testSupport/reactDom';
import { SignoffDiffViewer, groupFilesByTask, type SignoffDiffViewerProps } from './SignoffDiffViewer';
import {
  MAX_ANNOTATION_CHARS,
  MAX_ANNOTATIONS,
  MAX_COMPILED_CHARS,
  compileLineAnnotations,
  draftKey,
  EDITS_PREFIX,
  stageAssistantSignoffEdit,
  useSignoffAnnotations,
  type LineAnnotation,
  type PendingEdit,
  type SignoffAnnotationsController,
} from './signoffAnnotations';

const EN = MESSAGES.en.guided.signOff.diff;
const ZH = MESSAGES.zh.guided.signOff.diff;
const HEAD = 'c'.repeat(40);

/** The viewer reads only the header and the lines of a hunk. */
function hunk(header: string, lines: RunDiffLine[]): NonNullable<RunDiffFile['hunks']>[number] {
  return { old_start: 1, old_lines: 1, new_start: 1, new_lines: 1, header, lines };
}
const added = (line: number, text: string): RunDiffLine => ({ type: 'add', old: null, new: line, text });

const CORE_LINES = [hunk('@@ -10,5 +10,4 @@', [
  { type: 'context', old: 10, new: 10, text: 'def run():' },
  { type: 'del', old: 11, new: null, text: '    old_call()' },
  { type: 'context', old: 12, new: 11, text: '    keep()' },
  { type: 'del', old: 13, new: null, text: '    old_other()' },
  added(12, '    new_call()'),
  { type: 'context', old: 14, new: 13, text: '    return 1' },
])];

function small(path: string): RunDiffFile['hunks'] {
  return [hunk('@@ -1 +1 @@', [{ type: 'del', old: 1, new: null, text: `old ${path}` }, added(1, `new ${path}`)])];
}

function file(path: string, overrides: Partial<RunDiffFile> = {}): RunDiffFile {
  return {
    path, status: 'modified', binary: false, additions: 1, deletions: 1, priority: 4,
    reasons: [{ kind: 'routine' }], task_ids: [], milestone_ids: [], hunks: small(path),
    deferred: false, truncated: false, ...overrides,
  };
}

const BIG_HUNKS = [hunk('@@ -0,0 +1,2 @@', [added(1, 'first big line'), added(2, 'second big line')])];

const FILES: RunDiffFile[] = [
  file('src/core.py', {
    priority: 1, additions: 1, deletions: 2, hunks: CORE_LINES,
    reasons: [{ kind: 'review_flagged', source: 'task', id: 'M1-T1' }, { kind: 'reworked', milestone_id: 'M2', round: 2 }],
    task_ids: ['M1-T1', 'M1-T2'], milestone_ids: ['M1', 'M2'],
  }),
  file('src/retry.py', { priority: 2, reasons: [{ kind: 'reworked', task_id: 'M2-T1' }], task_ids: ['M2-T1'], milestone_ids: ['M2'] }),
  file('src/fix_only.py', { priority: 2, reasons: [{ kind: 'reworked', milestone_id: 'M1', round: 1 }], milestone_ids: ['M1'] }),
  ...['a', 'b', 'c'].map((name) => file(`src/p2_${name}.py`, {
    priority: 2, reasons: [{ kind: 'reworked', task_id: 'M1-T1' }], task_ids: ['M1-T1'], milestone_ids: ['M1'],
  })),
  file('src/big.py', {
    priority: 3, status: 'added', additions: 900, deletions: 0, deferred: true, hunks: null,
    reasons: [{ kind: 'core_task', task_id: 'M1-T2' }], task_ids: ['M1-T2'], milestone_ids: ['M1'],
  }),
  file('scripts/run.sh', { hunks: [] }),
  file('src/old.py', { status: 'deleted', additions: 0, task_ids: ['M2-T1'], milestone_ids: ['M2'] }),
  file('assets/logo.png', { priority: 5, binary: true, hunks: null, additions: 0, deletions: 0, reasons: [{ kind: 'docs' }] }),
  file('docs/guide.md', { priority: 5, truncated: true, reasons: [{ kind: 'docs' }] }),
];

/** The plan's order, which the task view follows; M1-T3 and M3 changed no file and do not show. */
const MILESTONES: RunDiffMilestone[] = [
  { id: 'M1', title: 'Backend diff module', tasks: [
    { id: 'M1-T1', title: 'Parse patches' }, { id: 'M1-T2', title: '' }, { id: 'M1-T3', title: 'No files' },
  ] },
  { id: 'M2', title: '', tasks: [{ id: 'M2-T1', title: 'Viewer' }] },
  { id: 'M3', title: 'Nothing changed', tasks: [{ id: 'M3-T1', title: 'Idle' }] },
];

function diffOf(files: RunDiffFile[] = FILES, milestones: RunDiffMilestone[] = MILESTONES): RunDiffResponse {
  return {
    run_id: 'run-42', base_sha: 'b'.repeat(40), head_sha: HEAD, files, milestones,
    totals: { files: files.length, additions: files.reduce((sum, item) => sum + item.additions, 0),
      deletions: files.reduce((sum, item) => sum + item.deletions, 0) },
  };
}

const TWO_HUNKS = [
  hunk('@@ -1 +1,2 @@', [{ type: 'context', old: 1, new: 1, text: 'top' }, added(2, 'added near the top')]),
  hunk('@@ -20 +21,2 @@', [{ type: 'context', old: 20, new: 21, text: 'bottom' }, added(22, 'added near the bottom')]),
];

function seeded(annotations: LineAnnotation[]) {
  return memoryStorage({ [draftKey('/repo', 'run-42')]: JSON.stringify({ head_sha: HEAD, annotations }) });
}

function note(overrides: Partial<LineAnnotation> = {}): LineAnnotation {
  return { id: 'n1', path: 'src/core.py', side: 'new', start: 12, end: 12, text: 'Why the new call?', quote: '+    new_call()', ...overrides };
}

const bigLoader = () => vi.fn(async (path: string) => diffOf([file(path, { additions: 900, deletions: 0, hunks: BIG_HUNKS })]));

type HarnessProps = Omit<SignoffDiffViewerProps, 'annotations'>;

let controller: SignoffAnnotationsController;
/** How often the viewer read the notes, which it does once per render. */
let viewerReads = 0;
/** Every scroll to an element, which the test DOM does not have by itself. */
let scrolled: [TestElement, ScrollIntoViewOptions][] = [];

beforeEach(() => {
  scrolled = [];
  Object.assign(TestElement.prototype, { scrollIntoView(this: TestElement, options: ScrollIntoViewOptions) { scrolled.push([this, options]); } });
});

afterEach(() => {
  delete (TestElement.prototype as { scrollIntoView?: unknown }).scrollIntoView;
  unmountAll();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function Harness(props: HarnessProps) {
  const current = useSignoffAnnotations({
    workspace: '/repo', runId: props.diff.run_id, headSha: props.diff.head_sha, enabled: props.canAnnotate,
  });
  controller = current;
  const annotations: SignoffAnnotationsController = {
    ...current,
    get annotations() {
      viewerReads += 1;
      return current.annotations;
    },
  };
  return createElement(SignoffDiffViewer, { ...props, annotations });
}

/** A boolean, so a failure does not make the runner print two whole test DOM trees. */
function hasFocus(element: TestElement | undefined) {
  return element !== undefined && (document as unknown as TestDocument).activeElement === element;
}

/** Without `storage` the window has no localStorage, as in the sign-off tests. */
async function mountDiffViewer(overrides: Partial<HarnessProps> = {}, storage?: object) {
  let props: HarnessProps = {
    diff: diffOf(), locale: 'en', canAnnotate: true,
    loadFile: bigLoader(), ...overrides,
  };
  const { container, render } = await mount(createElement(Harness, props), {
    setup: ({ win }) => { Object.assign(win, { localStorage: storage }); },
  });
  const rerender = async (next: Partial<HarnessProps>) => {
    props = { ...props, ...next };
    await render(createElement(Harness, props));
  };

  const all = (predicate: (el: TestElement) => boolean) => collectElements(container, predicate);
  const sections = (path: string) => all((el) => el.tagName === 'SECTION' && el.attributes['data-diff-file'] === path);
  const section = (path: string) => {
    const found = sections(path)[0];
    assert(found, `Missing file ${path}`);
    return found;
  };
  const inside = (scope: TestElement, predicate: (el: TestElement) => boolean) => collectElements(scope, predicate);
  const action = (scope: TestElement, name: string) => inside(scope, (el) => el.attributes['data-action'] === name)[0];
  const lineButton = (path: string, side: string, line: number) => inside(section(path), (el) =>
    el.tagName === 'BUTTON' && el.attributes['data-line-side'] === side && el.attributes['data-line-number'] === String(line))[0];
  const click = async (el: TestElement | undefined, event: object = {}) => {
    assert(el, 'Missing element to click');
    await act(async () => { (propsOf(el).onClick as (event: object) => void)({ shiftKey: false, currentTarget: el, ...event }); });
  };
  const input = () => all((el) => el.tagName === 'INPUT')[0];
  const find = (value: string) => act(async () => { (propsOf(input()).onChange as (event: object) => void)({ currentTarget: { value } }); });
  /** Runs the nearest key handler, on the element or around it, and tells whether it took the key. */
  const keyDown = async (el: TestElement | undefined, key: string, { isComposing = false, ...event }: { isComposing?: boolean; keyCode?: number; shiftKey?: boolean } = {}) => {
    const handles = (node: TestElement) => 'onKeyDown' in propsOf(node);
    const owner = el && (handles(el) ? el : findAncestor(el, handles));
    assert(owner, 'Missing element for the key');
    const preventDefault = vi.fn();
    await act(async () => {
      (propsOf(owner).onKeyDown as (event: object) => void)({
        key, keyCode: 0, shiftKey: false, nativeEvent: { isComposing }, target: el, currentTarget: owner, preventDefault, stopPropagation: () => undefined, ...event,
      });
    });
    return preventDefault.mock.calls.length > 0;
  };
  const press = (key: string, event?: Parameters<typeof keyDown>[2]) => keyDown(input(), key, event);
  const textarea = () => all((el) => el.tagName === 'TEXTAREA')[0];
  const type = async (value: string) => {
    const field = textarea();
    assert(field, 'Missing note field');
    await act(async () => { (propsOf(field).onChange as (event: object) => void)({ currentTarget: { value } }); });
  };
  const button = (name: string) => all((el) => el.attributes['data-action'] === name)[0];
  const editorTitle = () => all((el) => (el.attributes.class ?? '').split(' ').includes('signoff-diff__editor-title'))[0]?.textContent;
  const isOpen = (path: string) => section(path).attributes['data-open'] === 'true';
  const open = async (path: string) => {
    if (!isOpen(path)) await click(action(section(path), 'toggle'));
  };
  /** Opens the file and writes a note on one line, without saving it. */
  const write = async (path: string, side: string, line: number, text: string) => {
    await open(path);
    await click(lineButton(path, side, line));
    await type(text);
  };
  const save = () => click(button('save'));
  const typeAndSave = (text: string) => type(text).then(save);
  const writeAndSave = (path: string, side: string, line: number, text: string) => write(path, side, line, text).then(save);
  const radio = (name: 'priority' | 'task') => all((el) => el.attributes.role === 'radio')[name === 'priority' ? 0 : 1];
  const rows = (path: string) => inside(section(path), (el) => el.tagName === 'TR' && 'data-line-type' in el.attributes);
  const badges = (path: string) => inside(section(path), (el) => 'data-reason' in el.attributes).map((el) => el.textContent);
  return { container, props, input, find, press, write, typeAndSave, writeAndSave, radio, rows, badges, rerender, all, sections, section, inside, action, lineButton, click, keyDown, textarea, type,
    hasField: () => textarea() !== undefined, button, editorTitle, isOpen, open, text: () => container.textContent };
}

async function openDiff(path: string, ...args: Parameters<typeof mountDiffViewer>) {
  const view = await mountDiffViewer(...args);
  await view.open(path);
  return view;
}

describe('views', () => {
  test('the priority view lists every file once in server order with totals and localized reasons', async () => {
    const view = await mountDiffViewer();
    const paths = view.all((el) => el.tagName === 'SECTION' && 'data-diff-file' in el.attributes)
      .map((el) => el.attributes['data-diff-file']);
    expect(paths).toEqual(FILES.map(({ path }) => path));
    const { totals } = diffOf();
    expect(view.text()).toContain(EN.fileCount(FILES.length));
    expect(view.text()).toContain(EN.lineCounts(totals.additions, totals.deletions));
    expect(view.text()).toContain(`+${totals.additions} -${totals.deletions}`);
    expect(view.badges('src/core.py')).toEqual([EN.reasons.reviewFlaggedTask('M1-T1', 'Parse patches'), EN.reasons.reworkedMilestone('M2', 2, '')]);
    expect(view.badges('src/core.py')).toEqual(['Flagged in review: task M1-T1 - Parse patches', 'Reworked: milestone M2, round 2']);
    expect(view.badges('src/big.py')).toEqual(['Core task: M1-T2']);
    const radios = view.all((el) => el.attributes.role === 'radio');
    expect(radios.map((el) => [el.textContent, el.attributes['aria-checked']])).toEqual([
      [EN.viewPriority, 'true'], [EN.viewTask, 'false'],
    ]);
  });

  test('the task view groups by milestone and task, repeats shared files and keeps fixes and the rest apart', async () => {
    const view = await mountDiffViewer();
    await view.click(view.radio('task'));
    expect(view.radio('task').attributes['aria-checked']).toBe('true');
    const groups = view.all((el) => 'data-group' in el.attributes).map((el) => [
      el.attributes['data-group'],
      collectElements(el, (child) => child.tagName === 'SECTION' && 'data-diff-file' in child.attributes
        && findAncestor(child, (parent) => 'data-group' in parent.attributes) === el)
        .map((child) => child.attributes['data-diff-file']),
    ]);
    expect(groups).toEqual([
      ['milestone:M1', []],
      ['task:M1-T1', ['src/core.py', 'src/p2_a.py', 'src/p2_b.py', 'src/p2_c.py']],
      ['task:M1-T2', ['src/core.py', 'src/big.py']],
      ['fixes:M1', ['src/fix_only.py']],
      ['milestone:M2', []],
      ['task:M2-T1', ['src/retry.py', 'src/old.py']],
      ['fixes:M2', ['src/core.py']],
      ['other', ['scripts/run.sh', 'assets/logo.png', 'docs/guide.md']],
    ]);
    expect(view.sections('src/core.py')).toHaveLength(3);
    expect(view.all((el) => el.tagName === 'H4' && el.attributes.class === 'signoff-diff__group-title').map((el) => el.textContent)).toEqual([
      'Milestone M1 - Backend diff module', 'Milestone M2', EN.otherChanges,
    ]);
    expect(view.all((el) => el.tagName === 'H5').map((el) => el.textContent)).toEqual([
      'Task M1-T1 - Parse patches', 'Task M1-T2', EN.milestoneFixes, 'Task M2-T1 - Viewer', EN.milestoneFixes,
    ]);
  });

  test('groups and orders by the plan\'s milestones and tasks, not by their IDs', () => {
    const grouped = groupFilesByTask([
      file('a.py', { task_ids: ['setup'], milestone_ids: ['M10'] }),
      file('b.py', { task_ids: ['M2-T1'], milestone_ids: ['M2'] }),
      file('c.py', { task_ids: ['setup', 'M2-T1'], milestone_ids: ['M2', 'M10'] }),
      file('d.py', { task_ids: ['gone'], milestone_ids: ['M2'] }),
      file('e.py', { task_ids: ['gone'], milestone_ids: ['M9'] }),
      file('f.py'),
      file('g.py', { task_ids: ['M2-T2'], milestone_ids: ['M2'] }),
    ], [
      { id: 'M10', title: 'Setup', tasks: [{ id: 'setup', title: 'Scaffold' }] },
      { id: 'M2', title: '', tasks: [{ id: 'M2-T2', title: 'Second' }, { id: 'M2-T1', title: 'First' }, { id: 'M2-T3', title: 'Empty' }] },
      { id: 'M7', title: 'Empty', tasks: [] },
    ]);
    expect(grouped.milestones.map((group) => [group.milestoneId, group.title, group.tasks.map((task) => [task.taskId,
      task.title, task.files.map(({ path }) => path)]), group.fixes.map(({ path }) => path)])).toEqual([
      ['M10', 'Setup', [['setup', 'Scaffold', ['a.py', 'c.py']]], []],
      ['M2', '', [['M2-T2', 'Second', ['g.py']], ['M2-T1', 'First', ['b.py', 'c.py']]], ['d.py']],
    ]);
    expect(grouped.other.map(({ path }) => path)).toEqual(['e.py', 'f.py']);
  });

  test('a repeated id lists a file once, and each file is read a fixed number of times however long the plan is', () => {
    let reads = 0;
    const files = Array.from({ length: 50 }, (_, index) => Object.defineProperty(file(`f${index}.py`, { milestone_ids: ['M1', 'M1'] }),
      'task_ids', { get: () => { reads += 1; return [`T${index}`, `T${index}`]; } }));
    const plan = (count: number) => [{ id: 'M1', title: '', tasks: Array.from({ length: count }, (_, index) => ({ id: `T${index}`, title: '' })) }];
    const { milestones: [group], other } = groupFilesByTask(files, plan(49));
    expect(group.tasks.map((task) => task.files.map(({ path }) => path))).toEqual(files.slice(0, 49).map(({ path }) => [path]));
    expect([group.fixes.map(({ path }) => path), other]).toEqual([['f49.py'], []]);
    const short = reads;
    groupFilesByTask(files, plan(5000));
    expect(reads - short).toBeLessThanOrEqual(short);
  });

  test('without a plan every file is another change', () => {
    const grouped = groupFilesByTask(FILES, []);
    expect(grouped.milestones).toEqual([]);
    expect(grouped.other).toEqual(FILES);
  });

  test('renders in Chinese', async () => {
    const view = await mountDiffViewer({ locale: 'zh', canAnnotate: false });
    for (const text of [ZH.viewPriority, ZH.viewTask, ZH.reasons.reworkedMilestone('M2', 2, ''), '返修：里程碑 M2，第 2 轮',
      '评审标记：任务 M1-T1 · Parse patches']) expect(view.text()).toContain(text);
  });

  test('the view switch moves with the arrow keys', async () => {
    const view = await mountDiffViewer();
    await view.keyDown(view.radio('priority'), 'Enter');
    expect(view.radio('priority').attributes['aria-checked']).toBe('true');
    await view.keyDown(view.radio('priority'), 'ArrowRight');
    expect([view.radio('priority').attributes['aria-checked'], view.radio('task').attributes['aria-checked']]).toEqual(['false', 'true']);
    expect([view.radio('priority').attributes.tabindex, view.radio('task').attributes.tabindex]).toEqual(['-1', '0']);
    expect(hasFocus(view.radio('task'))).toBe(true);
    expect(view.all((el) => el.attributes['data-group'] === 'other')).toHaveLength(1);
    await view.keyDown(view.radio('task'), 'ArrowUp');
    expect(view.radio('priority').attributes['aria-checked']).toBe('true');
    expect(hasFocus(view.radio('priority'))).toBe(true);
  });

  test('a run without code changes says so', async () => {
    const view = await mountDiffViewer({ diff: diffOf([]) });
    expect(view.text()).toContain(EN.noChanges);
    expect(view.all((el) => el.attributes.role === 'radio')).toEqual([]);
  });
});

describe('repair risk at sign-off (AC23, AC34, AC35)', () => {
  test('a historical review flag stays visible on a passed run, and an unknown risk kind shows its code', async () => {
    const flagged = file('src/flagged.py', {
      priority: 1,
      reasons: [{ kind: 'review_flagged', source: 'task', id: 'M1-T1' }, { kind: 'evidence_gap' } as unknown as RunDiffFile['reasons'][number]],
      task_ids: ['M1-T1'], milestone_ids: ['M1'],
    });
    const view = await mountDiffViewer({ diff: diffOf([flagged]) });
    expect(view.badges('src/flagged.py')).toEqual([EN.reasons.reviewFlaggedTask('M1-T1', 'Parse patches'), 'evidence_gap']);
  });
});

describe('files', () => {
  test('starts with all files collapsed and toggles each file on click', async () => {
    const view = await mountDiffViewer();
    expect(FILES.filter(({ path }) => view.isOpen(path))).toEqual([]);
    for (const path of ['src/core.py', 'src/p2_c.py']) {
      for (const open of [true, false]) {
        expect(view.action(view.section(path), 'toggle').attributes['aria-expanded']).toBe(String(!open));
        await view.click(view.action(view.section(path), 'toggle'));
        expect(view.isOpen(path)).toBe(open);
      }
    }
  });

  test('shows the lines with both numbers, a sign and a type for each line', async () => {
    const view = await openDiff('src/core.py');
    const rows = view.rows('src/core.py');
    expect(rows.map((row) => row.attributes['data-line-type'])).toEqual(['context', 'del', 'context', 'del', 'add', 'context']);
    expect(rows[1].textContent).toBe('11-    old_call()');
    expect(rows[4].textContent).toBe('12+    new_call()');
    expect(view.section('src/core.py').textContent).toContain('@@ -10,5 +10,4 @@');
  });

  test('marks only what changed inside a replaced line, and nothing when the line is new or rewritten', async () => {
    const lines: RunDiffLine[] = [
      { type: 'del', old: 1, new: null, text: 'timeout = 3000  # 毫秒' }, { type: 'del', old: 2, new: null, text: 'retry()' },
      { type: 'add', old: null, new: 1, text: 'timeout = 300  # 毫秒' }, { type: 'add', old: null, new: 2, text: 'give_up(now, "x")' },
      { type: 'add', old: null, new: 3, text: 'log("late")' },
    ];
    // The indent is not a likeness.
    const deep = ' '.repeat(20);
    lines.push({ type: 'context', old: 3, new: 4, text: '' }, { type: 'del', old: 4, new: null, text: `${deep}total = price * count` }, { type: 'add', old: null, new: 5, text: `${deep}amount = quote(item)` },
      { type: 'context', old: 5, new: 6, text: '' }, { type: 'del', old: 6, new: null, text: 'for item in items:' }, { type: 'add', old: null, new: 7, text: 'if not items:' });
    const view = await openDiff('src/wait.py', { diff: diffOf([file('src/wait.py', { additions: 5, deletions: 4, hunks: [hunk('', lines)] })]) });
    const rows = view.rows('src/wait.py');
    const changed = rows.map((row) => view.inside(row, (el) => el.className === 'signoff-diff__change').map((el) => el.textContent));
    expect(changed).toEqual([['3000'], [], ['300'], ...Array(8).fill([])]);
    expect(rows.every((row, index) => row.textContent.endsWith(lines[index].text))).toBe(true);
  });

  test('loads a deferred file on request and offers a retry when loading fails', async () => {
    const loadFile = bigLoader().mockRejectedValueOnce(new ApiError(500, 'boom'));
    const view = await openDiff('src/big.py', { loadFile });
    expect(view.section('src/big.py').textContent).toContain(EN.deferred);
    expect(loadFile).not.toHaveBeenCalled();
    await view.click(view.action(view.section('src/big.py'), 'load'));
    expect(loadFile).toHaveBeenCalledExactlyOnceWith('src/big.py');
    expect(view.section('src/big.py').textContent).toContain(EN.loadFailed);
    await view.click(view.action(view.section('src/big.py'), 'retry'));
    expect(loadFile).toHaveBeenCalledTimes(2);
    expect(view.section('src/big.py').textContent).toContain('second big line');
    expect(view.section('src/big.py').textContent).not.toContain(EN.deferred);
  });

  test('a deferred file from another commit cannot be mixed into the current diff', async () => {
    const view = await openDiff('src/big.py', {
      loadFile: async (path) => ({ ...diffOf([file(path, { hunks: BIG_HUNKS })]), head_sha: 'a'.repeat(40) }),
    });
    await view.click(view.action(view.section('src/big.py'), 'load'));
    expect(view.section('src/big.py').textContent).toContain(EN.loadFailed);
    expect(view.section('src/big.py').textContent).not.toContain('second big line');
  });

  test('explains binary, hunk-less and truncated files, and offers no open actions on a deleted file', async () => {
    const onOpenPath = vi.fn(async () => undefined);
    const view = await mountDiffViewer({ onOpenPath });
    for (const path of ['assets/logo.png', 'scripts/run.sh', 'docs/guide.md']) await view.open(path);
    expect(view.section('assets/logo.png').textContent).toContain(EN.binary);
    expect(view.section('scripts/run.sh').textContent).toContain(EN.noHunks);
    expect(view.section('docs/guide.md').textContent).toContain(EN.truncated);
    for (const [path, name] of [['docs/guide.md', 'load'], ['docs/guide.md', 'retry'], ['src/old.py', 'open'], ['src/old.py', 'reveal']]) {
      expect(view.action(view.section(path), name) === undefined).toBe(true);
    }
    await view.click(view.action(view.section('src/retry.py'), 'open'));
    await view.click(view.action(view.section('src/retry.py'), 'reveal'));
    expect(onOpenPath.mock.calls).toEqual([[{ path: 'src/retry.py', reveal: false }], [{ path: 'src/retry.py', reveal: true }]]);
    expect(view.all((el) => 'data-primary' in el.attributes)).toEqual([]);
  });

  test('marks a shortened line', async () => {
    const hunks = [hunk('@@ -0,0 +1 @@', [{ ...added(1, 'x'.repeat(2000)), clipped: true }])];
    const view = await openDiff('src/long.py', { diff: diffOf([file('src/long.py', { priority: 1, hunks })]) });
    expect(view.section('src/long.py').textContent).toContain(EN.lineClipped);
  });
});

describe('going to a file or a note', () => {
  const ODD = ['src/签收 "页".tsx', "docs/it's [x].md", 'win\\Dir\\a.ts'];

  async function mountLocator(overrides: Partial<HarnessProps> = {}, storage?: object) {
    const view = await mountDiffViewer({ diff: diffOf([...FILES, ...ODD.map((path) => file(path))]), ...overrides }, storage);
    const hits = () => view.all((el) => el.attributes['data-action'] === 'locate-file');
    return { ...view, hits, status: () => view.all((el) => el.attributes.role === 'status')[0].textContent };
  }

  test('part of a path in any case and with either separator finds the file; Enter and a click open it and focus its header', async () => {
    const view = await mountLocator();
    const paths = () => view.hits().map((el) => el.textContent);
    await view.find('  SRC\\P2_ ');
    expect([paths(), view.status()]).toEqual([['src/p2_a.py', 'src/p2_b.py', 'src/p2_c.py'], EN.locateCount(3, 20)]);
    expect(await view.press('Enter')).toBe(true);
    await view.click(view.hits()[2]);
    expect(FILES.filter(({ path }) => view.isOpen(path)).map(({ path }) => path)).toEqual(['src/p2_a.py', 'src/p2_c.py']);
    for (const [index, path] of ODD.entries()) {
      await view.find(path.replaceAll('\\', '/'));
      expect(paths()).toEqual([path]);
      await view.press('Enter');
      const toggle = view.action(view.section(path), 'toggle');
      expect([view.isOpen(path), hasFocus(toggle), scrolled.length]).toEqual([true, true, index + 3]);
      expect(scrolled.at(-1)![0] === toggle).toBe(true);
    }
    await view.find('nowhere');
    expect([paths(), view.status(), await view.press('Enter')]).toEqual([[], EN.locateCount(0, 20), false]);
    // Every file is still listed, in its order.
    expect(view.all((el) => 'data-diff-file' in el.attributes)).toHaveLength(FILES.length + ODD.length);
  });

  test('Enter and Esc leave a word being composed alone; Esc clears a query and otherwise passes on', async () => {
    const view = await mountLocator();
    await view.find('core');
    for (const composing of [{ isComposing: true }, { keyCode: 229 }]) {
      for (const key of ['Enter', 'Escape']) expect(await view.press(key, composing)).toBe(false);
    }
    expect([propsOf(view.input()).value, view.isOpen('src/core.py')]).toEqual(['core', false]);
    expect(await view.press('Escape')).toBe(true);
    expect([propsOf(view.input()).value, view.hits(), hasFocus(view.input())]).toEqual(['', [], true]);
    expect(await view.press('Escape')).toBe(false);
    await view.find('core');
    await view.click(view.button('locate-clear'));
    expect([propsOf(view.input()).value, view.button('locate-clear')]).toEqual(['', undefined]);
  });

  test('at most 20 files are listed, a whole path first; few files need no search and another start commit clears it', async () => {
    const many = [...Array.from({ length: 30 }, (_, index) => file(`lib/${index}/index.ts`)), file('index.ts')];
    const view = await mountLocator({ diff: diffOf(many) });
    await view.find('index.ts');
    expect([view.hits().length, view.hits()[0].textContent, view.status()]).toEqual([20, 'index.ts', EN.locateCount(31, 20)]);
    await view.rerender({ diff: { ...diffOf(many), base_sha: 'a'.repeat(40) } });
    expect(propsOf(view.input()).value).toBe('');
    await view.rerender({ diff: diffOf(FILES.slice(0, 10)) });
    expect(view.input()).toBeUndefined();
  });

  test('searching and going to a file render no diff while typing and keep an unsaved note', async () => {
    const storage = memoryStorage();
    const view = await mountLocator({}, storage);
    await view.write('src/core.py', 'new', 12, 'Half written');
    const [before, saved] = [viewerReads, [...storage.data]];
    await view.find('retry');
    expect(viewerReads).toBe(before);
    await view.press('Enter');
    await view.press('Escape');
    expect([propsOf(view.textarea()).value, [...storage.data], controller.annotations]).toEqual(['Half written', saved, []]);
  });

  test('a listed note scrolls to its own line in the first place its file shows, also while it is edited', async () => {
    const id = 'odd"]\\id';
    const view = await mountLocator({}, seeded([note({ id }), note({ id: 'n2', path: ODD[0], side: 'old', start: 1, end: 1 })]));
    await view.click(view.radio('task'));
    const go = (index: number) => view.click(view.all((el) => el.attributes['data-action'] === 'locate')[index]);
    await go(0);
    expect(scrolled.at(-1)![0] === view.inside(view.section('src/core.py'), (el) => el.attributes['data-annotation'] === id)[0]).toBe(true);
    expect([scrolled.at(-1)![1].block, hasFocus(view.action(view.section('src/core.py'), 'toggle'))]).toEqual(['center', true]);
    await view.click(view.action(view.section('src/core.py'), 'edit'));
    await go(0);
    expect(scrolled.at(-1)![0] === view.lineButton('src/core.py', 'new', 12)).toBe(true);
    await go(1);
    expect(view.section(ODD[0]).contains(scrolled.at(-1)![0])).toBe(true);
  });

  test.each([
    ['still loads', note({ path: 'src/big.py' })], ['lost the line', note({ start: 99, end: 99 })],
  ])('a note whose file %s goes to the header of that file', async (_name, target) => {
    const view = await mountLocator({ loadFile: () => new Promise(() => {}) }, seeded([target]));
    await view.click(view.button('locate'));
    const toggle = view.action(view.section(target.path), 'toggle');
    expect([hasFocus(toggle), scrolled.length, scrolled[0][0] === toggle, scrolled[0][1].block]).toEqual([true, 1, true, 'start']);
  });
});

describe('rendering', () => {
  test('only a change to a file renders its lines again, and what it calls is never out of date', async () => {
    let reads = 0;
    const watched = { ...CORE_LINES[0], get lines() { reads += 1; return CORE_LINES[0].lines; } };
    const diff = diffOf(FILES.map((item) => item.path === 'src/core.py' ? { ...item, hunks: [watched] } : item));
    const stale = vi.fn(async () => { throw new Error('An old handler ran.'); });
    const view = await openDiff('src/core.py', { diff, loadFile: stale, onOpenPath: stale }, seeded([note()]));
    const before = reads;
    await view.open('src/retry.py');
    await view.click(view.action(view.section('src/big.py'), 'toggle'));
    await view.writeAndSave('src/retry.py', 'new', 1, 'Elsewhere');
    const [loadFile, onOpenPath] = [bigLoader(), vi.fn(async () => undefined)];
    await view.rerender({ loadFile, onOpenPath });
    await view.click(view.action(view.section('src/big.py'), 'load'));
    await view.click(view.action(view.section('src/core.py'), 'open'));
    expect([reads, loadFile.mock.calls.length, onOpenPath.mock.calls.length, stale.mock.calls.length]).toEqual([before, 1, 1, 0]);
    await view.writeAndSave('src/core.py', 'new', 10, 'Here');
    expect(reads).toBeGreaterThan(before);
    expect(controller.annotations.map(({ text }) => text)).toEqual([note().text, 'Elsewhere', 'Here']);
  });
});

describe('a long file', () => {
  const LONG = 'src/long.py';
  /** One replaced block, whose removed lines come first, and then as many one-line blocks as asked for. */
  function long(pairs: number, singles = 0) {
    const pair = Array.from({ length: pairs }, (_, index) => index);
    const lines = [...pair.map((index): RunDiffLine => ({ type: 'del', old: index + 1, new: null, text: `call(before, ${index})` })),
      ...pair.map((index) => added(index + 1, `call(after, ${index})`))];
    return [hunk('@@ replaced @@', lines),
      ...Array.from({ length: singles }, (_, index) => hunk(`@@ ${index} @@`, [added(pairs + index + 1, `single ${index}`)]))];
  }

  /** Frames run only when asked for, so each batch can be looked at. */
  async function openLong(hunks: RunDiffFile['hunks'], storage?: object, canAnnotate = true) {
    const frames = new Map<number, () => void>();
    vi.stubGlobal('requestAnimationFrame', (run: () => void) => { frames.set(frames.size + 1, run); return frames.size; });
    vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames.delete(id); });
    const view = await openDiff(LONG, { diff: diffOf([file(LONG, { hunks }), file('src/retry.py')]), canAnnotate }, storage);
    const frame = () => act(async () => { const due = [...frames.values()]; frames.clear(); due.forEach((run) => run()); });
    const finish = async () => { for (let left = 100; frames.size > 0 && left > 0; left -= 1) await frame(); };
    /** The result line of the search, the marked rows and how often the page scrolled. */
    const found = () => [view.all((el) => el.attributes.role === 'status').at(-1)!.textContent,
      view.rows(LONG).filter((row) => row.attributes['aria-current'] === 'true').map((row) => row.textContent), scrolled.length];
    return { ...view, frames, frame, finish, found };
  }

  test('up to 800 lines show at once; more follow in order, a few blocks per frame, until every line is there', async () => {
    const short = await openLong(long(400));
    expect([short.rows(LONG).length, short.frames.size, short.text().includes(EN.linesShown(800))]).toEqual([800, 0, false]);
    unmountAll();
    const hunks = long(1000, 600);
    const view = await openLong(hunks);
    const texts = () => view.rows(LONG).map((row) => row.textContent.replace(/^\d+[+-]/, ''));
    const all = hunks.flatMap(({ lines }) => lines.map(({ text }) => text));
    const first = view.rows(LONG)[0];
    for (let before = 0; view.frames.size > 0; await view.frame()) {
      const shown = texts();
      expect(shown.length - before).toBeGreaterThan(0);
      expect(shown.length - before).toBeLessThanOrEqual(512);
      expect(shown).toEqual(all.slice(0, shown.length));
      expect([view.text().includes(EN.linesLoading(2600)), view.text().includes(EN.linesShown(2600))]).toEqual([true, false]);
      before = shown.length;
    }
    expect(texts()).toEqual(all);
    expect(view.text()).toContain(EN.linesShown(2600));
    expect(view.rows(LONG)[0] === first).toBe(true);
    expect(view.inside(view.section(LONG), (el) => el.className === 'signoff-diff__hunk').map((el) => el.textContent)).toEqual(hunks.map(({ header }) => header));
    // A removed line and its replacement sit in different blocks.
    const marked = [0, 1000].map((index) => view.inside(view.rows(LONG)[index], (el) => el.className === 'signoff-diff__change').map((el) => el.textContent));
    expect(marked).toEqual([['before'], ['after']]);
  });

  test('folding the file stops the work, and lines already shown are not rendered again', async () => {
    let reads = 0;
    const hunks = long(1000);
    Object.defineProperty(hunks[0].lines[0], 'clipped', { get: () => { reads += 1; return false; } });
    const view = await openLong(hunks);
    const before = reads;
    await view.finish();
    await view.click(view.lineButton(LONG, 'new', 900));
    expect([view.rows(LONG).length, reads]).toEqual([2000, before]);
    await view.click(view.action(view.section(LONG), 'toggle'));
    await view.open(LONG);
    expect(view.frames.size).toBe(1);
    await view.click(view.action(view.section(LONG), 'toggle'));
    expect(view.frames.size).toBe(0);
  });

  test('a range over several blocks is noted while the rest loads, and the focus returns to its line in another block', async () => {
    const view = await openLong(long(1000), memoryStorage());
    await view.frame();
    await view.write(LONG, 'old', 500, 'Whole range');
    await view.click(view.lineButton(LONG, 'old', 100), { shiftKey: true });
    expect([view.editorTitle(), propsOf(view.textarea()).value]).toEqual([EN.range('old', 100, 500), 'Whole range']);
    const field = view.textarea();
    await view.finish();
    expect([view.textarea() === field, hasFocus(field), view.rows(LONG).filter((row) => row.attributes['data-selected']).length]).toEqual([true, true, 401]);
    await view.click(view.button('save'));
    expect(hasFocus(view.lineButton(LONG, 'old', 100))).toBe(true);
    expect(controller.annotations[0].quote).toMatch(/^-call\(before, 99\)\n[^]*\n\.\.\. \(395 more lines\)$/);
  });

  test('a range picked upwards gives the focus back to its first line, also while the file, opened again, still loads', async () => {
    const view = await openLong(long(1000), memoryStorage());
    for (const close of [
      () => view.click(view.button('cancel')), () => view.keyDown(view.textarea(), 'Escape'), () => view.click(view.button('save')),
    ]) {
      await view.finish();
      await view.write(LONG, 'old', 900, 'Upwards');
      await view.click(view.lineButton(LONG, 'old', 300), { shiftKey: true });
      await view.click(view.action(view.section(LONG), 'toggle'));
      await view.open(LONG);
      expect([propsOf(view.textarea()).value, view.lineButton(LONG, 'old', 600) === undefined]).toEqual(['Upwards', true]);
      await close();
      expect(hasFocus(view.lineButton(LONG, 'old', 300))).toBe(true);
    }
  });

  test.each([
    ['wide characters', { text: '汉'.repeat(1000) }, 2000], ['tabs', { text: '\t'.repeat(300) }, 1200], ['emoji', { text: '\u2705'.repeat(100) }, 250],
    ['the clipped mark', { text: 'x'.repeat(2000), clipped: true }, 2000 + EN.lineClipped.length],
  ])('the width kept for the longest line counts %s', async (_label, line, columns) => {
    const view = await openLong([hunk('', [{ ...added(1, ''), ...line }]), ...long(500)]);
    const blocks = view.inside(view.section(LONG), (el) => el.className === 'signoff-diff__blocks')[0];
    expect(Number(blocks.style['--columns'])).toBeGreaterThanOrEqual(columns);
  });

  test('an unsaved edit and a followed note show before their turn, keep their place, and later batches leave the focus alone', async () => {
    const far = (line: number) => note({ path: LONG, start: line, end: line, quote: `+call(after, ${line - 1})` });
    const storage = seeded([far(600)]);
    storage.data.set(draftKey('/repo', 'run-42', EDITS_PREFIX), JSON.stringify({ head_sha: HEAD, annotations: [{ ...far(990), id: null, text: 'Half' }] }));
    const view = await openLong(long(1000), storage);
    expect([propsOf(view.textarea()).value, view.lineButton(LONG, 'new', 600) === undefined]).toEqual(['Half', true]);
    await view.click(view.button('locate'));
    expect(view.inside(view.section(LONG), (el) => el.attributes['data-annotation'] === 'n1').length).toBe(1);
    await view.click(view.button('cancel'));
    expect(hasFocus(view.lineButton(LONG, 'new', 990))).toBe(true);
    const elsewhere = view.action(view.section('src/retry.py'), 'toggle');
    elsewhere.focus();
    await view.finish();
    expect([hasFocus(elsewhere), view.rows(LONG).length]).toEqual([true, 2000]);
  });

  test.each([
    ['while it loads', false, true], ['once it is all there', true, true], ['without revision rights', false, false],
  ])('its code is found %s: typing stays put, Enter and the buttons go round the matching lines', async (_name, loaded, canAnnotate) => {
    const view = await openLong(long(1000), memoryStorage(), canAnnotate);
    if (loaded) await view.finish();
    view.input().focus();
    await view.find('(AFTER, 99');
    expect(view.found()).toEqual([EN.findCount(0, 11), [], 0]);
    const steps = [() => view.press('Enter', { shiftKey: true }), () => view.press('Enter'), () => view.click(view.button('find-next')),
      () => view.click(view.button('find-previous')), () => view.click(view.button('find-previous'))];
    for (const [index, [position, line]] of [[11, 999], [1, 99], [2, 990], [1, 99], [11, 999]].entries()) {
      await steps[index]();
      expect(view.found()).toEqual([EN.findCount(position, 11), [`${line + 1}+call(after, ${line})`], index + 1]);
      expect([scrolled[index][0].attributes['aria-current'], scrolled[index][1].block, hasFocus(view.input())]).toEqual(['true', 'center', true]);
    }
    // Only the first block and the two gone to were drawn early.
    expect(view.rows(LONG).length).toBe(loaded ? 2000 : 128 + 128 + 80);
    await view.finish();
    expect([view.rows(LONG).length, scrolled.length]).toEqual([2000, 5]);
  });

  test('reveal a suffix across changed spans again, then return to the line number', async () => {
    const hunks = long(500);
    const prefix = 'İ汉\t'.repeat(40);
    for (const line of hunks[0].lines) line.text = prefix + line.text;
    const view = await openLong(hunks);
    const box = Object.assign(view.section(LONG).querySelectorAll('.signoff-diff__scroll')[0], { clientWidth: 200, clientLeft: 1, scrollLeft: 0 });
    const range = { setStart: vi.fn(), setEnd: vi.fn(), getBoundingClientRect: () => ({ left: 901 - box.scrollLeft, width: 100 }) };
    Object.assign(view.container.ownerDocument, { createRange: () => range });
    await view.find('(AFTER, 499');
    expect(range.setStart).not.toHaveBeenCalled();
    for (const key of ['Enter', 'find-next']) {
      box.scrollLeft = 0;
      if (key === 'Enter') await view.press(key);
      else await view.click(view.button(key));
      expect(box.scrollLeft).toBeGreaterThanOrEqual(700);
      expect(box.scrollLeft).toBeLessThanOrEqual(800);
    }
    expect(range.setStart).toHaveBeenCalledWith(expect.objectContaining({ textContent: prefix + 'call(' }), prefix.length + 4);
    expect(range.setEnd).toHaveBeenCalledWith(expect.objectContaining({ textContent: ', 499)' }), 5);
    box.clientWidth = 60;
    await view.click(view.button('find-previous'));
    expect(box.scrollLeft).toBe(800);
    await view.find(':500');
    await view.press('Enter');
    expect(box.scrollLeft).toBe(0);
  });

  test('a search reads the code as written, on every kind of line and in this file alone; :number is a line after the change', async () => {
    const odd: RunDiffLine[] = [{ type: 'context', old: 5000, new: 5000, text: '  a.*(b)[c] \\d "签收"' }, { type: 'del', old: 5001, new: null, text: 'port:5001' }];
    const view = await openLong([...long(1000), hunk('@@ odd @@', odd)], seeded([note({ path: LONG, text: 'Only in a note' })]));
    for (const [query, count] of [['  a.*(B)[c] \\D', 1], ['签收', 1], ['   a.', 0], ['PORT:5001', 1], ['before, 7', 111], [':5000', 1], [':5001', 0],
      [':12x', 0], ['@@', 0], ['Only in a note', 0], [EN.findNext, 0], ['src/retry.py', 0]] as const) {
      await view.find(query);
      expect([query, view.found()]).toEqual([query, [EN.findCount(0, count), [], 0]]);
      expect(view.button('find-next').hasAttribute('disabled')).toBe(count === 0);
    }
    expect(await view.press('Enter')).toBe(false);
    await view.find(':600');
    // The same line again, after the page was scrolled by hand.
    for (const times of [1, 2]) {
      await view.press('Enter');
      expect(view.found()).toEqual([EN.findCount(1, 1), ['600+call(after, 599)'], times]);
    }
    unmountAll();
    expect((await openLong(long(400))).input()).toBeUndefined();
  });

  test('a search leaves composed words, notes and the focus alone, renders no line while typing, and Esc ends it', async () => {
    let reads = 0;
    const hunks = long(1000);
    Object.defineProperty(hunks[0].lines[0], 'clipped', { get: () => { reads += 1; return false; } });
    const view = await openLong(hunks, memoryStorage());
    const before = [reads, viewerReads];
    await view.find('after, 700');
    for (const composing of [{ isComposing: true }, { keyCode: 229 }]) {
      for (const key of ['Enter', 'Escape']) expect(await view.press(key, composing)).toBe(false);
    }
    await view.press('Enter');
    expect([[reads, viewerReads], view.found()]).toEqual([before, [EN.findCount(1, 1), ['701+call(after, 700)'], 1]]);
    // A note from the line found to one in another block, while the rest still loads.
    await view.write(LONG, 'new', 701, 'From here');
    await view.find('after, 899');
    await view.press('Enter');
    await view.click(view.lineButton(LONG, 'new', 900), { shiftKey: true });
    await view.finish();
    await view.rerender({ locale: 'zh' });
    expect([view.editorTitle(), propsOf(view.textarea()).value, hasFocus(view.textarea())]).toEqual([ZH.range('new', 701, 900), 'From here', true]);
    expect([view.found()[0], view.rows(LONG).filter((row) => row.attributes['aria-current']).length, scrolled.length]).toEqual([ZH.findCount(1, 1), 1, 2]);
    expect(await view.press('Escape')).toBe(true);
    expect([propsOf(view.input()).value, view.found(), hasFocus(view.input()), view.hasField()]).toEqual(['', ['', [], 2], true, true]);
    expect(await view.press('Escape')).toBe(false);
    await view.click(view.action(view.section(LONG), 'toggle'));
    await view.open(LONG);
    expect([propsOf(view.input()).value, scrolled.length]).toEqual(['', 2]);
  });
});

describe('line notes', () => {
  test('a click on a line number writes a note on that line, quoted with its sign', async () => {
    const storage = memoryStorage();
    const view = await openDiff('src/core.py', {}, storage);
    expect(view.text()).toContain(EN.notesHint);
    const button = view.lineButton('src/core.py', 'new', 12);
    expect(button.attributes['aria-label']).toBe(EN.annotateLine('new', 12));
    await view.click(button);
    expect(view.text()).toContain(EN.range('new', 12, 12));
    await view.typeAndSave('  Why the new call?  ');
    expect(controller.annotations).toEqual([expect.objectContaining({
      path: 'src/core.py', side: 'new', start: 12, end: 12, text: 'Why the new call?', quote: '+    new_call()',
    })]);
    expect(view.textarea()).toBeUndefined();
    const row = view.inside(view.section('src/core.py'), (el) => el.tagName === 'TR' && el.attributes['data-line-type'] === 'add')[0];
    expect(row.attributes['data-annotated']).toBe('true');
    expect(view.section('src/core.py').textContent).toContain('Why the new call?');
    expect(view.text()).toContain(EN.notesTitle(1));
    expect(JSON.parse(storage.data.get(draftKey('/repo', 'run-42'))!).annotations).toHaveLength(1);
  });

  test('Shift and a click on another line of the same side and block covers the lines between', async () => {
    const view = await openDiff('src/core.py');
    await view.open('src/retry.py');
    await view.click(view.lineButton('src/core.py', 'old', 11));
    await view.click(view.lineButton('src/core.py', 'old', 13), { shiftKey: true });
    expect(view.text()).toContain(EN.range('old', 11, 13));
    await view.typeAndSave('Both calls were removed.');
    expect(controller.annotations[0]).toMatchObject({
      side: 'old', start: 11, end: 13, quote: '-    old_call()\n     keep()\n-    old_other()',
    });

    await view.click(view.lineButton('src/core.py', 'new', 12));
    await view.click(view.lineButton('src/core.py', 'new', 10), { shiftKey: true });
    await view.typeAndSave('Whole function.');
    expect(controller.annotations[1]).toMatchObject({
      side: 'new', start: 10, end: 12, quote: ' def run():\n     keep()\n+    new_call()',
    });

    // Another side, or another file, starts a new selection instead of extending one.
    await view.click(view.lineButton('src/core.py', 'old', 11));
    await view.click(view.lineButton('src/core.py', 'new', 13), { shiftKey: true });
    expect(view.text()).toContain(EN.range('new', 13, 13));
    await view.click(view.lineButton('src/retry.py', 'new', 1), { shiftKey: true });
    expect(view.text()).toContain(EN.range('new', 1, 1));
  });

  test('Shift and a click in another block of the same file starts a new one-line selection', async () => {
    const view = await openDiff('src/two.py', { diff: diffOf([file('src/two.py', { priority: 1, hunks: TWO_HUNKS })]) });
    await view.click(view.lineButton('src/two.py', 'new', 2));
    await view.click(view.lineButton('src/two.py', 'new', 22), { shiftKey: true });
    expect(view.editorTitle()).toBe(EN.range('new', 22, 22));
    await view.click(view.lineButton('src/two.py', 'new', 21), { shiftKey: true });
    expect(view.editorTitle()).toBe(EN.range('new', 21, 22));
  });

  test('saving, cancelling or opening a note to edit forgets where a Shift range would start', async () => {
    const view = await openDiff('src/core.py', {}, seeded([note({ id: 'n9', path: 'src/retry.py', start: 1, end: 1, text: 'Retry note.' })]));
    await view.open('src/retry.py');
    await view.writeAndSave('src/core.py', 'old', 11, 'First.');
    await view.click(view.lineButton('src/core.py', 'old', 13), { shiftKey: true });
    expect(view.editorTitle()).toBe(EN.range('old', 13, 13));

    await view.click(view.button('cancel'));
    await view.click(view.lineButton('src/core.py', 'old', 11), { shiftKey: true });
    expect(view.editorTitle()).toBe(EN.range('old', 11, 11));

    await view.click(view.action(view.section('src/retry.py'), 'edit'));
    await view.click(view.button('cancel'));
    await view.click(view.lineButton('src/core.py', 'old', 13), { shiftKey: true });
    expect(view.editorTitle()).toBe(EN.range('old', 13, 13));
  });

  test('saving hands focus back to the line that opened the field, or to the end of an edited note', async () => {
    const view = await openDiff('src/core.py');
    await view.click(view.lineButton('src/core.py', 'new', 12));
    await view.click(view.lineButton('src/core.py', 'new', 10), { shiftKey: true });
    await view.typeAndSave('Whole function.');
    expect(hasFocus(view.lineButton('src/core.py', 'new', 10))).toBe(true);

    await view.click(view.action(view.section('src/core.py'), 'edit'));
    expect(hasFocus(view.textarea())).toBe(true);
    await view.typeAndSave('Whole function, again.');
    expect(controller.annotations.map(({ text }) => text)).toEqual(['Whole function, again.']);
    expect(hasFocus(view.lineButton('src/core.py', 'new', 12))).toBe(true);
  });

  test('a note being written hides while notes are not allowed and comes back with its text', async () => {
    const view = await openDiff('src/core.py', {}, seeded([note({ id: 'n9', path: 'src/retry.py', start: 1, end: 1, text: 'Earlier note.' })]));
    await view.open('src/retry.py');
    await view.write('src/core.py', 'new', 12, 'Half written');
    await view.rerender({ canAnnotate: false });
    expect(view.hasField()).toBe(false);
    expect(view.all((el) => 'data-line-side' in el.attributes).length).toBe(0);
    expect(view.text()).not.toContain('Earlier note.');
    expect(view.text()).not.toContain(EN.notesTitle(1));
    expect(controller.annotations).toHaveLength(1);

    await view.rerender({ canAnnotate: true });
    expect(propsOf(view.textarea()).value).toBe('Half written');
    expect(view.editorTitle()).toBe(EN.range('new', 12, 12));
    await view.click(view.button('save'));
    expect(controller.annotations.map(({ text, start }) => [text, start])).toEqual([['Earlier note.', 1], ['Half written', 12]]);

    await view.click(view.action(view.section('src/retry.py'), 'edit'));
    await view.type('Earlier note, edited');
    await view.rerender({ canAnnotate: false });
    expect(view.hasField()).toBe(false);
    await view.rerender({ canAnnotate: true });
    expect(propsOf(view.textarea()).value).toBe('Earlier note, edited');
  });

  test('typing a note does not render the viewer again; saving does', async () => {
    const view = await openDiff('src/core.py');
    await view.click(view.lineButton('src/core.py', 'new', 12));
    const before = viewerReads;
    await view.type('W');
    await view.type('Wh');
    await view.type('x'.repeat(MAX_ANNOTATION_CHARS + 1));
    expect(view.text()).toContain(EN.limitText(MAX_ANNOTATION_CHARS));
    await view.type('Why?');
    expect(viewerReads).toBe(before);
    expect(propsOf(view.textarea()).value).toBe('Why?');
    expect(view.text()).toContain(EN.charCount(4, MAX_ANNOTATION_CHARS));
    await view.click(view.button('save'));
    expect(viewerReads).toBeGreaterThan(before);
    expect(controller.annotations.map(({ text }) => text)).toEqual(['Why?']);
  });

  test('line numbers say which side they count, and a line with a note says so in words', async () => {
    const view = await openDiff('src/core.py', {}, seeded([note()]));
    expect(view.lineButton('src/core.py', 'new', 12).attributes['aria-label']).toBe(EN.annotateLine('new', 12));
    expect(view.lineButton('src/core.py', 'old', 11).attributes['aria-label']).toBe(EN.annotateLine('old', 11));
    expect(EN.annotateLine('new', 12)).not.toBe(EN.annotateLine('old', 12));
    const rows = view.rows('src/core.py');
    expect(rows.map((row) => row.textContent.includes(EN.lineAnnotated))).toEqual([false, false, false, false, true, false]);
  });

  test('a note can be edited from its line and deleted from the list, which also finds its file', async () => {
    const view = await openDiff('src/core.py', {}, seeded([note(), note({ id: 'n2', path: 'src/retry.py', start: 1, end: 1, text: 'Second.' })]));
    expect(controller.annotations).toHaveLength(2);
    const items = view.all((el) => el.attributes['data-annotation-item'] !== undefined);
    expect(items.map((el) => el.attributes['data-annotation-item'])).toEqual(['n1', 'n2']);

    await view.click(view.inside(view.section('src/core.py'), (el) => el.attributes['data-action'] === 'edit')[0]);
    expect(propsOf(view.textarea()).value).toBe('Why the new call?');
    await view.typeAndSave('Why not keep the old call?');
    expect(controller.annotations[0].text).toBe('Why not keep the old call?');

    await view.click(view.action(view.section('src/core.py'), 'toggle'));
    expect(view.isOpen('src/core.py')).toBe(false);
    await view.click(view.inside(items[0], (el) => el.attributes['data-action'] === 'locate')[0]);
    expect(view.isOpen('src/core.py')).toBe(true);
    expect((document as unknown as TestDocument).activeElement).toBe(view.action(view.section('src/core.py'), 'toggle'));

    await view.click(view.action(view.all((el) => el.attributes['data-annotation-item'] === 'n2')[0], 'remove'));
    expect(controller.annotations.map(({ id }) => id)).toEqual(['n1']);
  });

  test.each([['loads by itself', false], ['can be loaded by hand when that fails', true]])('a deferred file with a note %s, so the note sits on its line', async (_name, fails) => {
    const loadFile = bigLoader();
    if (fails) loadFile.mockRejectedValueOnce(new ApiError(500, 'boom'));
    const view = await mountDiffViewer({ loadFile }, seeded([note({ path: 'src/big.py', start: 2, end: 2, quote: '+second big line' })]));
    expect(loadFile).toHaveBeenCalledExactlyOnceWith('src/big.py');
    await view.click(view.action(view.section('src/big.py'), 'toggle'));
    expect(view.section('src/big.py').textContent.includes(EN.loadFailed)).toBe(fails);
    if (fails) await view.click(view.action(view.section('src/big.py'), 'retry'));
    expect(loadFile).toHaveBeenCalledTimes(fails ? 2 : 1);
    const row = view.inside(view.section('src/big.py'), (el) => el.tagName === 'TR' && el.attributes['data-annotated'] === 'true');
    expect(row.map((el) => el.textContent)).toEqual([`${EN.lineAnnotated}2+second big line`]);
  });

  test('at 100 notes no line takes another and the reason is shown', async () => {
    const full = Array.from({ length: MAX_ANNOTATIONS }, (_, index) => note({ id: `n${index}`, start: 12, end: 12 }));
    const view = await openDiff('src/core.py', {}, seeded(full));
    expect(view.text()).toContain(EN.limitCount(MAX_ANNOTATIONS));
    const button = view.lineButton('src/core.py', 'new', 10);
    expect(button.hasAttribute('disabled')).toBe(true);
    await view.click(button);
    expect(view.textarea()).toBeUndefined();
  });

  test('a note over 2,000 characters cannot be saved and says why', async () => {
    const view = await openDiff('src/core.py');
    await view.click(view.lineButton('src/core.py', 'new', 10));
    const save = () => view.button('save');
    expect(save().hasAttribute('disabled')).toBe(true);
    await view.type('x'.repeat(MAX_ANNOTATION_CHARS + 1));
    expect(save().hasAttribute('disabled')).toBe(true);
    expect(view.text()).toContain(EN.limitText(MAX_ANNOTATION_CHARS));
    await view.click(save());
    expect(controller.annotations).toEqual([]);
    await view.type('x'.repeat(MAX_ANNOTATION_CHARS));
    expect(save().hasAttribute('disabled')).toBe(false);
    expect(view.text()).not.toContain(EN.limitText(MAX_ANNOTATION_CHARS));
  });

  test('notes that compile to more than 40,000 characters say they cannot be sent; exactly 40,000 pass', async () => {
    const notes = Array.from({ length: 37 }, (_, index) => note({ id: `n${index}`, start: 12, end: 12, text: 'y'.repeat(1000) }));
    const fileOrder = FILES.map(({ path }) => path);
    const missing = MAX_COMPILED_CHARS - compileLineAnnotations(notes, fileOrder).length;
    expect([MAX_COMPILED_CHARS, 1001 + missing <= MAX_ANNOTATION_CHARS]).toEqual([40000, true]);
    const withLast = (length: number) => [...notes.slice(0, -1), { ...notes[notes.length - 1], text: 'y'.repeat(length) }];
    expect(compileLineAnnotations(withLast(1000 + missing), fileOrder).length).toBe(MAX_COMPILED_CHARS);
    const exact = await mountDiffViewer({}, seeded(withLast(1000 + missing)));
    expect(exact.text()).not.toContain(EN.limitCompiled(MAX_COMPILED_CHARS));
    const over = await mountDiffViewer({}, seeded(withLast(1001 + missing)));
    expect(over.text()).toContain(EN.limitCompiled(MAX_COMPILED_CHARS));
  });

  test('without revision rights line numbers are plain text, no draft shows and storage is untouched', async () => {
    const storage = seeded([note()]);
    const view = await openDiff('src/core.py', { canAnnotate: false }, storage);
    expect(view.all((el) => 'data-line-side' in el.attributes)).toEqual([]);
    expect(view.section('src/core.py').textContent).toContain('12+    new_call()');
    expect(view.text()).not.toContain(note().text);
    expect(view.text()).not.toContain(EN.notesTitle(1));
    expect(view.text()).not.toContain(EN.notesHint);
    for (const method of [storage.getItem, storage.setItem, storage.removeItem]) expect(method).not.toHaveBeenCalled();
  });

  test('without local storage the viewer still works and says drafts stay on this page', async () => {
    const view = await openDiff('src/core.py');
    expect(view.text()).toContain(EN.storageUnavailable);
    await view.writeAndSave('src/core.py', 'new', 12, 'Kept in memory.');
    expect(controller.annotations).toHaveLength(1);
    const withStorage = await mountDiffViewer({}, memoryStorage());
    expect(withStorage.text()).not.toContain(EN.storageUnavailable);
  });

  test('when saving a draft fails, the viewer says drafts are not kept on this computer', async () => {
    const storage = { ...memoryStorage(), setItem: vi.fn(() => { throw new Error('quota'); }) };
    const view = await openDiff('src/core.py', {}, storage);
    expect(view.text()).not.toContain(EN.storageUnavailable);
    await view.writeAndSave('src/core.py', 'new', 12, 'Not saved here.');
    expect(storage.setItem).toHaveBeenCalled();
    expect(view.text()).toContain(EN.storageUnavailable);
    expect(view.text()).toContain('Not saved here.');
  });

  test('every line button is a real button reachable by keyboard', async () => {
    const view = await openDiff('src/core.py');
    const buttons = view.inside(view.section('src/core.py'), (el) => 'data-line-side' in el.attributes);
    expect(buttons.map((el) => [el.tagName, el.attributes.type, el.attributes['data-line-side'], el.attributes['data-line-number']]))
      .toEqual([
        ['BUTTON', 'button', 'new', '10'], ['BUTTON', 'button', 'old', '11'], ['BUTTON', 'button', 'new', '11'],
        ['BUTTON', 'button', 'old', '13'], ['BUTTON', 'button', 'new', '12'], ['BUTTON', 'button', 'new', '13'],
      ]);
    expect(buttons.some((el) => el.attributes.tabindex === '-1')).toBe(false);
  });
});

describe('unsaved edits', () => {
  const EDITS_KEY = draftKey('/repo', 'run-42', EDITS_PREFIX);
  const typed = (view: Awaited<ReturnType<typeof mountDiffViewer>>) => view.hasField() ? propsOf(view.textarea()).value : null;
  const focusOnBody = () => hasFocus((document as unknown as TestDocument).body);

  function pending(overrides: Partial<PendingEdit> = {}): PendingEdit {
    return { ...note(), id: null, text: 'Half written', ...overrides };
  }

  function withEdits(edits: PendingEdit[], notes: LineAnnotation[] = []) {
    const storage = seeded(notes);
    storage.data.set(EDITS_KEY, JSON.stringify({ head_sha: HEAD, annotations: edits }));
    return storage;
  }

  test('each line, file and view keeps its own text and shows it again without taking the focus', async () => {
    const view = await openDiff('src/core.py', {}, memoryStorage());
    await view.open('src/retry.py');
    await view.click(view.lineButton('src/core.py', 'new', 12));
    expect(hasFocus(view.textarea())).toBe(true);
    await view.type('On twelve');
    await view.click(view.lineButton('src/core.py', 'new', 10));
    expect(typed(view)).toBe('');
    expect(hasFocus(view.textarea())).toBe(true);
    await view.type('On ten');
    await view.click(view.lineButton('src/retry.py', 'new', 1));
    expect(typed(view)).toBe('');
    await view.type('In retry');
    await view.click(view.lineButton('src/core.py', 'new', 12));
    expect(typed(view)).toBe('On twelve');
    await view.click(view.lineButton('src/core.py', 'new', 10));
    expect(typed(view)).toBe('On ten');

    await view.keyDown(view.radio('priority'), 'ArrowRight');
    expect(view.hasField()).toBe(false);
    await view.keyDown(view.radio('task'), 'ArrowLeft');
    expect(typed(view)).toBe('On ten');
    expect(hasFocus(view.radio('priority'))).toBe(true);
    // The same line in the other view is the same place.
    await view.keyDown(view.radio('priority'), 'ArrowRight');
    await view.click(view.lineButton('src/core.py', 'new', 12));
    expect(typed(view)).toBe('On twelve');
  });

  test('a widened range takes its text along unless that range has its own', async () => {
    const view = await mountDiffViewer({}, withEdits([pending({ start: 10, end: 13, text: 'Its own' }), pending()]));
    await view.write('src/core.py', 'new', 11, 'Moves');
    await view.click(view.lineButton('src/core.py', 'new', 10), { shiftKey: true });
    expect([view.editorTitle(), typed(view)]).toEqual([EN.range('new', 10, 11), 'Moves']);
    expect(controller.readEdit(pending({ start: 11, end: 11 }))).toBeNull();
    expect(controller.readEdit(pending({ start: 10, end: 11 }))).toMatchObject({ text: 'Moves', quote: ' def run():\n     keep()' });

    await view.write('src/core.py', 'new', 13, 'Stays');
    await view.click(view.lineButton('src/core.py', 'new', 10), { shiftKey: true });
    expect(typed(view)).toBe('Its own');
    expect(controller.readEdit(pending({ start: 13, end: 13 }))?.text).toBe('Stays');
  });

  test.each([
    ['a new note', pending({ text: ' Half written ' }), []],
    ['an existing note', pending({ id: 'n1', text: 'Reworded' }), [note()]],
  ] as [string, PendingEdit, LineAnnotation[]][])('after a remount %s shows again and leaves the focus alone', async (_label, edit, notes) => {
    const storage = withEdits([pending({ path: 'src/retry.py', start: 1, end: 1 })], notes);
    const first = await openDiff('src/core.py', {}, storage);
    await first.click(edit.id ? first.action(first.section('src/core.py'), 'edit') : first.lineButton('src/core.py', 'new', 12));
    await first.type(edit.text);
    unmountAll();

    const onEditShown = vi.fn();
    const view = await mountDiffViewer({ onEditShown }, storage);
    // The page section around the files starts folded, so it is told to open.
    expect(onEditShown).toHaveBeenCalled();
    expect(FILES.filter(({ path }) => view.isOpen(path)).map(({ path }) => path)).toEqual(['src/core.py']);
    expect([view.editorTitle(), typed(view)]).toEqual([EN.range('new', 12, 12), edit.text]);
    expect(focusOnBody()).toBe(true);
    await view.click(view.button('save'));
    expect(controller.annotations.map(({ text }) => text)).toEqual([edit.text.trim()]);
    // The other unsaved edit does not open by itself once this one is done.
    expect(view.hasField()).toBe(false);
    expect(controller.latestEdit()?.path).toBe('src/retry.py');
  });

  test('cancel, Esc and saving close the field, hand the focus back to the line and, like deleting the note, forget the text', async () => {
    const storage = seeded([note()]);
    const view = await openDiff('src/core.py', {}, storage);
    const line = () => view.lineButton('src/core.py', 'new', 10);
    for (const [notes, finish] of [
      [1, () => view.click(view.button('cancel'))], [1, () => view.keyDown(view.textarea(), 'Escape')], [2, () => view.click(view.button('save'))],
    ] as const) {
      await view.write('src/core.py', 'new', 10, 'Going');
      for (const composing of [{ isComposing: true }, { keyCode: 229 }]) await view.keyDown(view.textarea(), 'Escape', composing);
      expect([typed(view), controller.latestEdit()?.text, storage.data.has(EDITS_KEY)]).toEqual(['Going', 'Going', true]);
      await finish();
      expect([view.hasField(), hasFocus(line()), controller.annotations.length, storage.data.has(EDITS_KEY)]).toEqual([false, true, notes, false]);
      await view.click(line());
      expect(typed(view)).toBe('');
    }

    const inNote = (attribute: string, name: string) => view.action(view.all((el) => el.attributes[attribute] === 'n1')[0], name);
    await view.click(inNote('data-annotation', 'edit'));
    await view.type('Reworded');
    // The field moves elsewhere first, so the deleted note is not the one being edited.
    await view.click(line());
    expect(controller.latestEdit()?.id).toBe('n1');
    await view.click(inNote('data-annotation-item', 'remove'));
    expect(controller.latestEdit()).toBeNull();
    unmountAll();
    expect((await mountDiffViewer({}, storage)).hasField()).toBe(false);
  });

  test('an edit waits while notes are not allowed, also from the start, and shows without taking the focus', async () => {
    const view = await mountDiffViewer({ canAnnotate: false }, withEdits([pending()]));
    expect([view.hasField(), view.isOpen('src/core.py')]).toEqual([false, false]);
    await view.rerender({ canAnnotate: true });
    expect(typed(view)).toBe('Half written');
    await view.write('src/core.py', 'new', 10, 'Mine');
    const toggle = view.action(view.section('src/core.py'), 'toggle');
    toggle.focus();
    await view.rerender({ canAnnotate: false });
    expect(view.hasField()).toBe(false);
    await view.rerender({ canAnnotate: true });
    expect(typed(view)).toBe('Mine');
    expect(hasFocus(toggle)).toBe(true);
  });

  test('a deferred file loads in full before its edit shows', async () => {
    let finish!: (diff: RunDiffResponse) => void;
    const loadFile = vi.fn(() => new Promise<RunDiffResponse>((resolve) => { finish = resolve; }));
    const view = await mountDiffViewer({ loadFile },
      withEdits([pending({ path: 'src/big.py', start: 2, end: 2, quote: '+second big line' })]));
    expect(loadFile).toHaveBeenCalledExactlyOnceWith('src/big.py');
    expect(view.hasField()).toBe(false);
    await act(async () => finish(diffOf([file('src/big.py', { hunks: BIG_HUNKS })])));
    expect([view.editorTitle(), typed(view)]).toEqual([EN.range('new', 2, 2), 'Half written']);
    expect(focusOnBody()).toBe(true);
  });

  test.each([
    ['file is gone', { path: 'src/gone.py' }],
    ['line is gone', { start: 99, end: 99 }],
    ['line holds other code', { quote: '+    another_call()' }],
    ['note is gone', { id: 'gone' }],
  ] as [string, Partial<PendingEdit>][])('an edit whose %s shows nowhere and breaks nothing', async (_label, overrides) => {
    const view = await mountDiffViewer({}, withEdits([pending(overrides)]));
    expect(view.hasField()).toBe(false);
    await view.writeAndSave('src/core.py', 'new', 10, 'Still works');
    expect(controller.annotations.map(({ text }) => text)).toEqual(['Still works']);
  });

  test('a staged suggestion shows at once in either view, joins text at its place and never takes over typing elsewhere', async () => {
    const scope = { workspace: '/repo', runId: 'run-42', headSha: HEAD };
    const stage = (edit: PendingEdit) => act(async () => { stageAssistantSignoffEdit(scope, edit); });
    const lines = Array.from('abcdefghi', (text, index) => added(index + 1, text));
    const view = await mountDiffViewer({ diff: diffOf([...FILES, file('src/long.py', { hunks: [{ ...BIG_HUNKS[0], lines }] })]) }, memoryStorage());
    await view.click(view.radio('task'));
    await stage(pending({ text: 'Suggested' }));
    expect([typed(view), focusOnBody(), controller.annotations]).toEqual(['Suggested', true, []]);
    await view.type('Mine');
    await stage(pending({ text: 'Suggested' }));
    expect(typed(view)).toBe('Mine\n\nSuggested');
    await stage(pending({ path: 'src/retry.py', start: 1, end: 1, quote: '+new src/retry.py', text: 'Elsewhere' }));
    expect([view.editorTitle(), typed(view)]).toEqual([EN.range('new', 12, 12), 'Mine\n\nSuggested']);
    await view.click(view.button('save'));
    expect([typed(view), controller.annotations.map(({ text }) => text)]).toEqual(['Elsewhere', ['Mine\n\nSuggested']]);
    await view.click(view.button('save'));
    await stage(pending({ path: 'src/long.py', start: 1, end: 9, quote: '+a\n+b\n+c\n+d\n+e\n+f\n... (3 more lines)', text: 'Long' }));
    expect([view.editorTitle(), typed(view)]).toEqual([EN.range('new', 1, 9), 'Long']);
  });

  test('at 100 notes an unsaved new note shows but cannot be saved', async () => {
    const full = Array.from({ length: MAX_ANNOTATIONS }, (_, index) => note({ id: `n${index}`, path: 'src/retry.py', start: 1, end: 1 }));
    const view = await mountDiffViewer({}, withEdits([pending()], full));
    expect(typed(view)).toBe('Half written');
    expect(view.button('save').hasAttribute('disabled')).toBe(true);
  });

  test('incrementing discardEpoch closes the open NoteEditor and clears its selection', async () => {
    const view = await mountDiffViewer({ discardEpoch: 0 }, memoryStorage());
    await view.write('src/core.py', 'new', 12, 'Unsaved note');
    expect([typed(view), controller.latestEdit()?.text]).toEqual(['Unsaved note', 'Unsaved note']);
    controller.clearEdits();
    await view.rerender({ discardEpoch: 1 });
    expect([view.hasField(), controller.latestEdit(), view.all((el) => el.attributes['data-selected'] === 'true')]).toEqual([false, null, []]);
    await view.click(view.lineButton('src/core.py', 'new', 12));
    expect(typed(view)).toBe('');
  });
});

describe('copy', () => {
  test.each(['en', 'zh'] as Locale[])('the %s notes copy keeps the limits in its sentences', (locale) => {
    const copy = MESSAGES[locale].guided.signOff.diff;
    expect(copy.limitCount(100)).toContain('100');
    expect(copy.limitText(2000)).toContain('2000');
    expect(copy.limitCompiled(40000)).toContain('40000');
  });

  // English copy must stay ASCII, so it writes `ID - title` where Chinese writes `ID · title`.
  test.each([['en', ' - '], ['zh', ' · ']] as [Locale, string][])('the %s headings and badges give an ID with its title, or the ID alone',
    (locale, separator) => {
      const copy = MESSAGES[locale].guided.signOff.diff;
      expect(copy.milestoneHeading('M1', 'Setup')).toContain(`M1${separator}Setup`);
      expect(copy.taskHeading('M1-T1', 'Parse')).toContain(`M1-T1${separator}Parse`);
      for (const text of [copy.milestoneHeading('M1', ''), copy.taskHeading('M1-T1', ''), copy.reasons.coreTask('M1-T1', '')]) {
        expect(text).not.toContain(separator);
      }
      for (const badge of [copy.reasons.reviewFlaggedTask('M1-T1', 'Parse'), copy.reasons.reworkedTask('M1-T1', 'Parse'),
        copy.reasons.coreTask('M1-T1', 'Parse')]) {
        expect(badge).toContain(`M1-T1${separator}Parse`);
      }
      expect(copy.reasons.reviewFlaggedMilestone('M2', 'Viewer')).toContain(`M2${separator}Viewer`);
      expect(copy.reasons.reworkedMilestone('M2', 3, 'Viewer')).toContain(`M2${separator}Viewer`);
      expect(copy.reasons.reworkedMilestone('M2', 3, 'Viewer')).toContain('3');
    });

  test('the searches say how many files or lines match, which are listed or shown, and that code is searched as far as loaded', () => {
    expect([EN.locateCount(1, 20), EN.locateCount(31, 20)]).toEqual([
      '1 file matches. Press Enter to go to the first.', '31 files match, first 20 listed. Press Enter to go to the first.']);
    expect([ZH.locateCount(0, 20), ZH.locateCount(31, 20)]).toEqual(['没有匹配的文件。', '匹配 31 个文件，列出前 20 个。按回车跳到第一个。']);
    expect([0, 1, 12].map((count) => EN.findCount(0, count))).toEqual(['No match in the code loaded for this file.',
      '1 line matches in the code loaded for this file. Press Enter to go to the first.', '12 lines match in the code loaded for this file. Press Enter to go to the first.']);
    expect([EN.findCount(3, 12), ZH.findCount(0, 0), ZH.findCount(3, 12)]).toEqual(['Match 3 of 12', '本文件已载入的代码中没有匹配的行。', '第 3 处，共 12 处']);
  });

  test('the English line counts say line for one and lines otherwise', () => {
    expect(EN.lineCounts(1, 3)).toBe('1 line added, 3 lines removed');
    expect(EN.lineCounts(2, 1)).toBe('2 lines added, 1 line removed');
    expect(EN.lineCounts(0, 0)).toBe('0 lines added, 0 lines removed');
  });

  test('the compiled limit speaks of the change request, and Chinese counts characters one way', () => {
    expect(EN.limitCompiled(40000)).toContain('change request');
    for (const text of [ZH.charCount(4, 2000), ZH.limitText(2000), ZH.limitCompiled(40000)]) expect(text).toContain('个字符');
    expect(ZH.notesHint).toContain('Shift');
    expect(EN.notesHint).toContain('same change block');
  });
});

describe('getRunDiff', () => {
  test('asks for the run diff, or one encoded file of it', async () => {
    const response = diffOf([]);
    const fetchImpl = vi.fn(async () => Response.json(response));
    const client = new BatonApiClient('', fetchImpl as unknown as typeof fetch);
    client.mode = 'local';
    await expect(client.getRunDiff('run 42/x')).resolves.toEqual(response);
    await client.getRunDiff('run-42', 'src/a b#.py');
    expect((fetchImpl.mock.calls as unknown[][]).map((call) => call[0])).toEqual([
      '/api/runs/run%2042%2Fx/diff', '/api/runs/run-42/diff?file=src%2Fa%20b%23.py',
    ]);
  });

  test('the standalone demo rejects as an unavailable diff without a request', async () => {
    const fetchImpl = vi.fn();
    const client = new BatonApiClient('', fetchImpl as unknown as typeof fetch);
    const failure = await client.getRunDiff('run-42').catch((error: unknown) => error);
    assert(failure instanceof ApiError);
    expect([failure.status, failure.code, failure.data?.reason]).toEqual([409, 'DIFF_UNAVAILABLE', 'demo']);
    expect(fetchImpl).not.toHaveBeenCalled();
  });
});
