import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { ApiError, BatonApiClient, type RunDiffFile, type RunDiffResponse } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { collectElements, findAncestor, propsOf, TestDocument, type TestElement } from '../../testSupport/reactDom';
import { SignoffDiffViewer, groupFilesByTask, type SignoffDiffViewerProps } from './SignoffDiffViewer';
import {
  MAX_ANNOTATION_CHARS,
  MAX_ANNOTATIONS,
  draftKey,
  useSignoffAnnotations,
  type LineAnnotation,
  type SignoffAnnotationsController,
} from './signoffAnnotations';

const EN = MESSAGES.en.guided.signOff.diff;
const ZH = MESSAGES.zh.guided.signOff.diff;
const HEAD = 'c'.repeat(40);

const CORE_LINES: RunDiffFile['hunks'] = [{
  old_start: 10, old_lines: 5, new_start: 10, new_lines: 4, header: '@@ -10,5 +10,4 @@',
  lines: [
    { type: 'context', old: 10, new: 10, text: 'def run():' },
    { type: 'del', old: 11, new: null, text: '    old_call()' },
    { type: 'context', old: 12, new: 11, text: '    keep()' },
    { type: 'del', old: 13, new: null, text: '    old_other()' },
    { type: 'add', old: null, new: 12, text: '    new_call()' },
    { type: 'context', old: 14, new: 13, text: '    return 1' },
  ],
}];

function small(path: string): RunDiffFile['hunks'] {
  return [{
    old_start: 1, old_lines: 1, new_start: 1, new_lines: 1, header: '@@ -1 +1 @@',
    lines: [{ type: 'del', old: 1, new: null, text: `old ${path}` }, { type: 'add', old: null, new: 1, text: `new ${path}` }],
  }];
}

function file(path: string, overrides: Partial<RunDiffFile> = {}): RunDiffFile {
  return {
    path, status: 'modified', binary: false, additions: 1, deletions: 1, priority: 4,
    reasons: [{ kind: 'routine' }], task_ids: [], milestone_ids: [], hunks: small(path),
    deferred: false, truncated: false, ...overrides,
  };
}

const BIG_HUNKS: RunDiffFile['hunks'] = [{
  old_start: 0, old_lines: 0, new_start: 1, new_lines: 2, header: '@@ -0,0 +1,2 @@',
  lines: [{ type: 'add', old: null, new: 1, text: 'first big line' }, { type: 'add', old: null, new: 2, text: 'second big line' }],
}];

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

function diffOf(files: RunDiffFile[] = FILES): RunDiffResponse {
  return {
    run_id: 'run-42', base_sha: 'b'.repeat(40), head_sha: HEAD, files,
    totals: { files: files.length, additions: files.reduce((sum, item) => sum + item.additions, 0),
      deletions: files.reduce((sum, item) => sum + item.deletions, 0) },
  };
}

function memoryStorage(seed: Record<string, string> = {}) {
  const data = new Map(Object.entries(seed));
  return {
    data,
    getItem: vi.fn((key: string) => data.get(key) ?? null),
    setItem: vi.fn((key: string, value: string) => { data.set(key, value); }),
    removeItem: vi.fn((key: string) => { data.delete(key); }),
  };
}

function seeded(annotations: LineAnnotation[]) {
  return memoryStorage({ [draftKey('run-42')]: JSON.stringify({ head_sha: HEAD, annotations }) });
}

function note(overrides: Partial<LineAnnotation> = {}): LineAnnotation {
  return { id: 'n1', path: 'src/core.py', side: 'new', start: 12, end: 12, text: 'Why the new call?', quote: '+    new_call()', ...overrides };
}

type HarnessProps = Omit<SignoffDiffViewerProps, 'annotations'>;

let root: Root | undefined;
let controller: SignoffAnnotationsController;

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = undefined;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function Harness(props: HarnessProps) {
  controller = useSignoffAnnotations({ runId: props.diff.run_id, headSha: props.diff.head_sha, enabled: props.canAnnotate });
  return createElement(SignoffDiffViewer, { ...props, annotations: controller });
}

/** Without `storage` the window has no localStorage, as in the sign-off tests. */
async function mount(overrides: Partial<HarnessProps> = {}, storage?: object) {
  if (root) act(() => root!.unmount());
  const document = new TestDocument();
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', {
    document, HTMLIFrameElement: class HTMLIFrameElement {}, ...(storage ? { localStorage: storage } : {}),
  });
  const props: HarnessProps = {
    diff: diffOf(), locale: 'en', canAnnotate: true,
    loadFile: vi.fn(async (path: string) => diffOf([file(path, { additions: 900, deletions: 0, hunks: BIG_HUNKS })])),
    ...overrides,
  };
  const container = document.createElement('div');
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => { root!.render(createElement(Harness, props)); });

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
  const textarea = () => all((el) => el.tagName === 'TEXTAREA')[0];
  const type = async (value: string) => {
    const field = textarea();
    assert(field, 'Missing note field');
    await act(async () => { (propsOf(field).onChange as (event: object) => void)({ currentTarget: { value } }); });
  };
  const isOpen = (path: string) => section(path).attributes['data-open'] === 'true';
  return { container, props, all, sections, section, inside, action, lineButton, click, textarea, type, isOpen,
    text: () => container.textContent };
}

describe('views', () => {
  test('the priority view lists every file once in server order with totals and localized reasons', async () => {
    const view = await mount();
    const paths = view.all((el) => el.tagName === 'SECTION' && 'data-diff-file' in el.attributes)
      .map((el) => el.attributes['data-diff-file']);
    expect(paths).toEqual(FILES.map(({ path }) => path));
    const { totals } = diffOf();
    expect(view.text()).toContain(EN.fileCount(FILES.length));
    expect(view.text()).toContain(EN.lineCounts(totals.additions, totals.deletions));
    expect(view.text()).toContain(`+${totals.additions} -${totals.deletions}`);
    const badges = view.inside(view.section('src/core.py'), (el) => 'data-reason' in el.attributes).map((el) => el.textContent);
    expect(badges).toEqual([EN.reasons.reviewFlaggedTask('M1-T1'), EN.reasons.reworkedMilestone('M2', 2)]);
    expect(badges[1]).toBe('Milestone M2 fix, round 2');
    const radios = view.all((el) => el.attributes.role === 'radio');
    expect(radios.map((el) => [el.textContent, el.attributes['aria-checked']])).toEqual([
      [EN.viewPriority, 'true'], [EN.viewTask, 'false'],
    ]);
  });

  test('the task view groups by milestone and task, repeats shared files and keeps fixes and the rest apart', async () => {
    const view = await mount();
    await view.click(view.all((el) => el.attributes['data-view'] === 'task')[0]);
    expect(view.all((el) => el.attributes['data-view'] === 'task')[0].attributes['aria-checked']).toBe('true');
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
    for (const heading of [EN.milestoneHeading('M1'), EN.taskHeading('M1-T2'), EN.milestoneFixes, EN.otherChanges]) {
      expect(view.text()).toContain(heading);
    }
  });

  test('groups follow milestone order and place a task without the usual prefix by its files', () => {
    const grouped = groupFilesByTask([
      file('a.py', { task_ids: ['setup'], milestone_ids: ['M10'] }),
      file('b.py', { task_ids: ['M2-T1'], milestone_ids: ['M2'] }),
      file('c.py', { task_ids: ['setup', 'M2-T1'], milestone_ids: ['M2', 'M10'] }),
    ]);
    expect(grouped.milestones.map((group) => [group.milestoneId, group.tasks.map((task) => [task.taskId,
      task.files.map(({ path }) => path)]), group.fixes.map(({ path }) => path)])).toEqual([
      ['M2', [['M2-T1', ['b.py', 'c.py']]], []],
      ['M10', [['setup', ['a.py', 'c.py']]], []],
    ]);
    expect(grouped.other).toEqual([]);
  });

  test('renders in Chinese', async () => {
    const markup = renderToStaticMarkup(createElement(SignoffDiffViewer, {
      diff: diffOf(), locale: 'zh', canAnnotate: false, loadFile: vi.fn(),
      annotations: { annotations: [], add: vi.fn(), update: vi.fn(), remove: vi.fn(), clear: vi.fn(),
        storageAvailable: true, limitReached: false },
    }));
    expect(markup).toContain(ZH.viewPriority);
    expect(markup).toContain(ZH.viewTask);
    expect(markup).toContain(ZH.reasons.reworkedMilestone('M2', 2));
    expect(markup).toContain('里程碑 M2 第 2 轮修复');
  });

  test('a run without code changes says so', async () => {
    const view = await mount({ diff: diffOf([]) });
    expect(view.text()).toContain(EN.noChanges);
    expect(view.all((el) => el.attributes.role === 'radio')).toEqual([]);
  });
});

describe('files', () => {
  test('opens at most the first five files of priority 1 and 2 and toggles the rest', async () => {
    const view = await mount();
    expect(FILES.filter(({ path }) => view.isOpen(path)).map(({ path }) => path)).toEqual([
      'src/core.py', 'src/retry.py', 'src/fix_only.py', 'src/p2_a.py', 'src/p2_b.py',
    ]);
    expect(view.isOpen('src/p2_c.py')).toBe(false);
    const toggle = view.action(view.section('src/p2_c.py'), 'toggle');
    expect(toggle.attributes['aria-expanded']).toBe('false');
    await view.click(toggle);
    expect(view.isOpen('src/p2_c.py')).toBe(true);
    await view.click(view.action(view.section('src/core.py'), 'toggle'));
    expect(view.isOpen('src/core.py')).toBe(false);
  });

  test('shows the lines with both numbers, a sign and a type for each line', async () => {
    const view = await mount();
    const rows = view.inside(view.section('src/core.py'), (el) => el.tagName === 'TR' && 'data-line-type' in el.attributes);
    expect(rows.map((row) => row.attributes['data-line-type'])).toEqual(['context', 'del', 'context', 'del', 'add', 'context']);
    expect(rows[1].textContent).toBe('11-    old_call()');
    expect(rows[4].textContent).toBe('12+    new_call()');
    expect(view.section('src/core.py').textContent).toContain('@@ -10,5 +10,4 @@');
  });

  test('loads a deferred file on request and offers a retry when loading fails', async () => {
    let fail = true;
    const loadFile = vi.fn(async (path: string) => {
      if (fail) throw new ApiError(500, 'boom');
      return diffOf([file(path, { hunks: BIG_HUNKS })]);
    });
    const view = await mount({ loadFile });
    await view.click(view.action(view.section('src/big.py'), 'toggle'));
    expect(view.section('src/big.py').textContent).toContain(EN.deferred);
    expect(loadFile).not.toHaveBeenCalled();
    await view.click(view.action(view.section('src/big.py'), 'load'));
    expect(loadFile).toHaveBeenCalledExactlyOnceWith('src/big.py');
    expect(view.section('src/big.py').textContent).toContain(EN.loadFailed);
    fail = false;
    await view.click(view.action(view.section('src/big.py'), 'retry'));
    expect(loadFile).toHaveBeenCalledTimes(2);
    expect(view.section('src/big.py').textContent).toContain('second big line');
    expect(view.section('src/big.py').textContent).not.toContain(EN.deferred);
  });

  test('explains binary, hunk-less and truncated files, and offers no open actions on a deleted file', async () => {
    const onOpenPath = vi.fn(async () => undefined);
    const view = await mount({ onOpenPath });
    for (const path of ['assets/logo.png', 'scripts/run.sh', 'docs/guide.md']) {
      await view.click(view.action(view.section(path), 'toggle'));
    }
    expect(view.section('assets/logo.png').textContent).toContain(EN.binary);
    expect(view.section('scripts/run.sh').textContent).toContain(EN.noHunks);
    expect(view.section('docs/guide.md').textContent).toContain(EN.truncated);
    expect(view.action(view.section('src/old.py'), 'open')).toBeUndefined();
    expect(view.action(view.section('src/old.py'), 'reveal')).toBeUndefined();
    await view.click(view.action(view.section('src/retry.py'), 'open'));
    await view.click(view.action(view.section('src/retry.py'), 'reveal'));
    expect(onOpenPath.mock.calls).toEqual([[{ path: 'src/retry.py', reveal: false }], [{ path: 'src/retry.py', reveal: true }]]);
    expect(view.all((el) => 'data-primary' in el.attributes)).toEqual([]);
  });

  test('marks a shortened line', async () => {
    const view = await mount({ diff: diffOf([file('src/long.py', { priority: 1, hunks: [{
      old_start: 0, old_lines: 0, new_start: 1, new_lines: 1, header: '@@ -0,0 +1 @@',
      lines: [{ type: 'add', old: null, new: 1, text: 'x'.repeat(2000), clipped: true }],
    }] })]) });
    expect(view.section('src/long.py').textContent).toContain(EN.lineClipped);
  });
});

describe('line notes', () => {
  test('a click on a line number writes a note on that line, quoted with its sign', async () => {
    const storage = memoryStorage();
    const view = await mount({}, storage);
    expect(view.text()).toContain(EN.notesHint);
    const button = view.lineButton('src/core.py', 'new', 12);
    expect(button.attributes['aria-label']).toBe(EN.annotateLine(12));
    await view.click(button);
    expect(view.text()).toContain(EN.rangeNew(12, 12));
    await view.type('  Why the new call?  ');
    await view.click(view.all((el) => el.attributes['data-action'] === 'save')[0]);
    expect(controller.annotations).toEqual([expect.objectContaining({
      path: 'src/core.py', side: 'new', start: 12, end: 12, text: 'Why the new call?', quote: '+    new_call()',
    })]);
    expect(view.textarea()).toBeUndefined();
    const row = view.inside(view.section('src/core.py'), (el) => el.tagName === 'TR' && el.attributes['data-line-type'] === 'add')[0];
    expect(row.attributes['data-annotated']).toBe('true');
    expect(view.section('src/core.py').textContent).toContain('Why the new call?');
    expect(view.text()).toContain(EN.notesTitle(1));
    expect(JSON.parse(storage.data.get(draftKey('run-42'))!).annotations).toHaveLength(1);
  });

  test('Shift and a click on another line of the same side and block covers the lines between', async () => {
    const view = await mount();
    await view.click(view.lineButton('src/core.py', 'old', 11));
    await view.click(view.lineButton('src/core.py', 'old', 13), { shiftKey: true });
    expect(view.text()).toContain(EN.rangeOld(11, 13));
    await view.type('Both calls were removed.');
    await view.click(view.all((el) => el.attributes['data-action'] === 'save')[0]);
    expect(controller.annotations[0]).toMatchObject({
      side: 'old', start: 11, end: 13, quote: '-    old_call()\n     keep()\n-    old_other()',
    });

    await view.click(view.lineButton('src/core.py', 'new', 12));
    await view.click(view.lineButton('src/core.py', 'new', 10), { shiftKey: true });
    await view.type('Whole function.');
    await view.click(view.all((el) => el.attributes['data-action'] === 'save')[0]);
    expect(controller.annotations[1]).toMatchObject({
      side: 'new', start: 10, end: 12, quote: ' def run():\n     keep()\n+    new_call()',
    });

    // Another side, or another file, starts a new selection instead of extending one.
    await view.click(view.lineButton('src/core.py', 'old', 11));
    await view.click(view.lineButton('src/core.py', 'new', 13), { shiftKey: true });
    expect(view.text()).toContain(EN.rangeNew(13, 13));
    await view.click(view.lineButton('src/retry.py', 'new', 1), { shiftKey: true });
    expect(view.text()).toContain(EN.rangeNew(1, 1));
  });

  test('a note can be edited from its line and deleted from the list, which also finds its file', async () => {
    const view = await mount({}, seeded([note(), note({ id: 'n2', path: 'src/retry.py', start: 1, end: 1, text: 'Second.' })]));
    expect(controller.annotations).toHaveLength(2);
    const items = view.all((el) => el.attributes['data-annotation-item'] !== undefined);
    expect(items.map((el) => el.attributes['data-annotation-item'])).toEqual(['n1', 'n2']);

    await view.click(view.inside(view.section('src/core.py'), (el) => el.attributes['data-action'] === 'edit')[0]);
    expect(propsOf(view.textarea()).value).toBe('Why the new call?');
    await view.type('Why not keep the old call?');
    await view.click(view.all((el) => el.attributes['data-action'] === 'save')[0]);
    expect(controller.annotations[0].text).toBe('Why not keep the old call?');

    await view.click(view.action(view.section('src/core.py'), 'toggle'));
    expect(view.isOpen('src/core.py')).toBe(false);
    await view.click(view.inside(items[0], (el) => el.attributes['data-action'] === 'locate')[0]);
    expect(view.isOpen('src/core.py')).toBe(true);
    expect((document as unknown as TestDocument).activeElement).toBe(view.action(view.section('src/core.py'), 'toggle'));

    await view.click(view.inside(view.all((el) => el.attributes['data-annotation-item'] === 'n2')[0],
      (el) => el.attributes['data-action'] === 'remove')[0]);
    expect(controller.annotations.map(({ id }) => id)).toEqual(['n1']);
  });

  test('a deferred file with a note loads by itself so the note sits on its line', async () => {
    const loadFile = vi.fn(async (path: string) => diffOf([file(path, { hunks: BIG_HUNKS })]));
    const view = await mount({ loadFile }, seeded([note({ path: 'src/big.py', start: 2, end: 2, quote: '+second big line' })]));
    expect(loadFile).toHaveBeenCalledExactlyOnceWith('src/big.py');
    await view.click(view.action(view.section('src/big.py'), 'toggle'));
    const row = view.inside(view.section('src/big.py'), (el) => el.tagName === 'TR' && el.attributes['data-annotated'] === 'true');
    expect(row.map((el) => el.textContent)).toEqual(['2+second big line']);
  });

  test('at 100 notes no line takes another and the reason is shown', async () => {
    const full = Array.from({ length: MAX_ANNOTATIONS }, (_, index) => note({ id: `n${index}`, start: 12, end: 12 }));
    const view = await mount({}, seeded(full));
    expect(view.text()).toContain(EN.limitCount(MAX_ANNOTATIONS));
    const button = view.lineButton('src/core.py', 'new', 10);
    expect(button.hasAttribute('disabled')).toBe(true);
    await view.click(button);
    expect(view.textarea()).toBeUndefined();
  });

  test('a note over 2,000 characters cannot be saved and says why', async () => {
    const view = await mount();
    await view.click(view.lineButton('src/core.py', 'new', 10));
    const save = () => view.all((el) => el.attributes['data-action'] === 'save')[0];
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

  test('notes that compile to more than 40,000 characters say they cannot be sent', async () => {
    const long = Array.from({ length: 25 }, (_, index) => note({ id: `n${index}`, text: 'y'.repeat(1900) }));
    const view = await mount({}, seeded(long));
    expect(view.text()).toContain(EN.limitCompiled(40000));
    const fine = await mount({}, seeded(long.slice(0, 3)));
    expect(fine.text()).not.toContain(EN.limitCompiled(40000));
  });

  test('without revision rights line numbers are plain text, no draft shows and storage is untouched', async () => {
    const storage = seeded([note()]);
    const view = await mount({ canAnnotate: false }, storage);
    expect(view.all((el) => 'data-line-side' in el.attributes)).toEqual([]);
    expect(view.section('src/core.py').textContent).toContain('12+    new_call()');
    expect(view.text()).not.toContain(note().text);
    expect(view.text()).not.toContain(EN.notesTitle(1));
    expect(view.text()).not.toContain(EN.notesHint);
    expect(storage.getItem).not.toHaveBeenCalled();
    expect(storage.setItem).not.toHaveBeenCalled();
    expect(storage.removeItem).not.toHaveBeenCalled();
  });

  test('without local storage the viewer still works and says drafts stay on this page', async () => {
    const view = await mount();
    expect(view.text()).toContain(EN.storageUnavailable);
    await view.click(view.lineButton('src/core.py', 'new', 12));
    await view.type('Kept in memory.');
    await view.click(view.all((el) => el.attributes['data-action'] === 'save')[0]);
    expect(controller.annotations).toHaveLength(1);
    const withStorage = await mount({}, memoryStorage());
    expect(withStorage.text()).not.toContain(EN.storageUnavailable);
  });

  test('every line button is a real button reachable by keyboard', async () => {
    const view = await mount();
    const buttons = view.inside(view.section('src/core.py'), (el) => 'data-line-side' in el.attributes);
    expect(buttons.map((el) => [el.tagName, el.attributes.type, el.attributes['data-line-side'], el.attributes['data-line-number']]))
      .toEqual([
        ['BUTTON', 'button', 'new', '10'], ['BUTTON', 'button', 'old', '11'], ['BUTTON', 'button', 'new', '11'],
        ['BUTTON', 'button', 'old', '13'], ['BUTTON', 'button', 'new', '12'], ['BUTTON', 'button', 'new', '13'],
      ]);
    expect(buttons.some((el) => el.attributes.tabindex === '-1')).toBe(false);
  });
});

describe('copy', () => {
  test.each(['en', 'zh'] as Locale[])('the %s notes copy keeps the limits in its sentences', (locale) => {
    const copy = MESSAGES[locale].guided.signOff.diff;
    expect(copy.limitCount(100)).toContain('100');
    expect(copy.limitText(2000)).toContain('2000');
    expect(copy.limitCompiled(40000)).toContain('40000');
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
