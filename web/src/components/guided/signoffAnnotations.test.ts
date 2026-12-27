import { act, createElement } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { RunDiffLine } from '../../api/client';
import { memoryStorage, mount, unmountAll } from '../../testSupport/reactDom';
import {
  EDITS_PREFIX,
  MAX_ANNOTATION_CHARS,
  MAX_ANNOTATIONS,
  MAX_COMPILED_CHARS,
  annotationQuote,
  compileLineAnnotations,
  compiledAnnotationsTooLong,
  draftKey,
  groupAnnotations,
  readDraft,
  sortAnnotations,
  stageAssistantSignoffEdit,
  useSignoffAnnotations,
  writeDraft,
  type DraftStorage,
  type LineAnnotation,
  type PendingEdit,
  type SignoffAnnotationsController,
  type SignoffAnnotationsOptions,
} from './signoffAnnotations';
import { waivedAnnotations, type WaivedAnnotation } from './signOffLineage';

const HEAD = 'f'.repeat(40);
const WS = 'D:\\Projects\\demo';
const OTHER_HEAD = 'e'.repeat(40);

function note(overrides: Partial<LineAnnotation> = {}): LineAnnotation {
  return {
    id: 'a1', path: 'src/vibebaton/handoff.py', side: 'new', start: 120, end: 120,
    text: 'Check the path first.', quote: '+    wt_path = takeover_worktree_path(repo, root, run_id, milestone_id)',
    ...overrides,
  };
}

const HUNK: RunDiffLine[] = [
  { type: 'context', old: 10, new: 10, text: 'def run():' },
  { type: 'del', old: 11, new: null, text: '    old_call()' },
  { type: 'del', old: 12, new: null, text: '    old_other()' },
  { type: 'add', old: null, new: 11, text: '    new_call()' },
  { type: 'context', old: 13, new: 12, text: '    return 1' },
];

describe('quote', () => {
  test('takes the lines of one side between the two line numbers, each with its type prefix', () => {
    expect(annotationQuote(HUNK, 'new', 10, 12)).toBe(' def run():\n+    new_call()\n     return 1');
    expect(annotationQuote(HUNK, 'old', 10, 13)).toBe(' def run():\n-    old_call()\n-    old_other()\n     return 1');
    expect(annotationQuote(HUNK, 'old', 12, 12)).toBe('-    old_other()');
  });

  test('keeps the first six lines and counts the rest', () => {
    const lines: RunDiffLine[] = Array.from({ length: 9 }, (_, index) => ({
      type: 'add', old: null, new: index + 1, text: `line ${index + 1}`,
    }));
    expect(annotationQuote(lines, 'new', 1, 9)).toBe(
      '+line 1\n+line 2\n+line 3\n+line 4\n+line 5\n+line 6\n... (3 more lines)');
    expect(annotationQuote(lines, 'new', 1, 6).split('\n')).toHaveLength(6);
  });
});

test('groupAnnotations keeps the list of every file whose notes did not change', () => {
  const [first, second, other] = [note(), note({ id: 'a2' }), note({ id: 'b1', path: 'src/b.py' })];
  const before = groupAnnotations([first, other, second], new Map());
  expect([...before]).toEqual([[first.path, [first, second]], ['src/b.py', [other]]]);
  const after = groupAnnotations([first, other, { ...second, text: 'Changed.' }], before);
  expect(after.get('src/b.py')).toBe(before.get('src/b.py'));
  expect(after.get(first.path)?.map(({ text }) => text)).toEqual([first.text, 'Changed.']);
  expect([...groupAnnotations([first], after).keys()]).toEqual([first.path]);
});

describe('compileLineAnnotations', () => {
  test('writes one exact block per note under an English heading, with no newline at the end', () => {
    const compiled = compileLineAnnotations([
      note({ id: 'b', path: 'src/b.py', start: 3, end: 5, side: 'old', quote: '-x\n y', text: '这里要先校验路径。' }),
      note({ id: 'a', path: 'src/a.py', start: 7, end: 7, quote: '+z', text: 'Keep the name.' }),
    ], ['src/a.py', 'src/b.py']);
    expect(compiled).toBe([
      '## Line annotations',
      '',
      '### Note on src/a.py:7 (new)',
      '',
      '```diff',
      '+z',
      '```',
      '',
      '```text',
      'Keep the name.',
      '```',
      '',
      '### Note on src/b.py:3-5 (old)',
      '',
      '```diff',
      '-x',
      ' y',
      '```',
      '',
      '```text',
      '这里要先校验路径。',
      '```',
    ].join('\n'));
    expect(compiled.endsWith('\n')).toBe(false);
  });

  test('is empty without notes', () => {
    expect(compileLineAnnotations([], ['src/a.py'])).toBe('');
  });

  test('orders by the priority order of files, then by start line; unknown paths go last by name', () => {
    const notes = [
      note({ id: '1', path: 'z.py', start: 1, end: 1 }),
      note({ id: '2', path: 'b.py', start: 30, end: 30 }),
      note({ id: '3', path: 'a.py', start: 9, end: 9 }),
      note({ id: '4', path: 'b.py', start: 4, end: 8 }),
      note({ id: '5', path: 'y.py', start: 1, end: 1 }),
    ];
    expect(sortAnnotations(notes, ['b.py', 'a.py']).map(({ id }) => id)).toEqual(['4', '2', '3', '5', '1']);
    const headings = compileLineAnnotations(notes, ['b.py', 'a.py']).split('\n').filter((line) => line.startsWith('### '));
    expect(headings).toEqual(['### Note on b.py:4-8 (new)', '### Note on b.py:30 (new)', '### Note on a.py:9 (new)',
      '### Note on y.py:1 (new)', '### Note on z.py:1 (new)']);
  });

  // tests/test_signoff_annotations_revision.py sends this same file as the block a revision note ends
  // with, so a change to the format here fails there too unless the fixture changes with it.
  test('compiles the shared fixture notes to the shared fixture text, character for character', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    // A Windows checkout may hold the fixture with CRLF line endings; the compiled text always uses LF.
    const fixture = (name: string) => readFileSync(
      new URL(`../../../../tests/fixtures/signoff_annotations/${name}`, import.meta.url), 'utf8',
    ).replace(/\r\n/g, '\n');
    const { annotations, file_order: fileOrder } = JSON.parse(fixture('annotations.json')) as {
      annotations: LineAnnotation[]; file_order: string[];
    };
    expect(compileLineAnnotations(annotations, fileOrder)).toBe(fixture('compiled.md'));
  });

  test('lengthens the fence when the quoted code contains three or more backticks', () => {
    const three = compileLineAnnotations([note({ quote: '+```js' })], []);
    expect(three).toContain('\n````diff\n+```js\n````\n');
    const four = compileLineAnnotations([note({ quote: '+````\n+``' })], []);
    expect(four).toContain('\n`````diff\n+````\n+``\n`````\n');
    expect(compileLineAnnotations([note({ quote: '+`x` and ``y``' })], [])).toContain('\n```diff\n');
  });

  test('keeps the note text word for word', () => {
    const text = 'Keep `foo()`; do not rename **bar**.\nSecond line, 第二行。';
    expect(compileLineAnnotations([note({ text })], []).endsWith(`\n\n\`\`\`text\n${text}\n\`\`\``)).toBe(true);
  });

  // A revision RFC is read for its acceptance criteria and verification commands; a note is fenced so
  // that what the user wrote there, headings, lists and code included, is never read as either.
  test('fences the note text, longer than any backtick run in it, so its headings, lists and code stay inside', () => {
    const text = [
      'Before merging:',
      '## Verification & Acceptance Criteria',
      '- the retry stays bounded',
      '```bash',
      'npm test',
      '```',
      '1. Run the new check.',
    ].join('\n');
    const compiled = compileLineAnnotations([note({ text })], []);
    expect(compiled.endsWith(`\n\n\`\`\`\`text\n${text}\n\`\`\`\``)).toBe(true);
    expect(compileLineAnnotations([note({ text: 'Two `` and five ````` backticks.' })], []))
      .toContain('\n``````text\nTwo `` and five ````` backticks.\n``````');
  });

  test('compiledAnnotationsTooLong is true only past 40,000 compiled characters', () => {
    const notes = Array.from({ length: 38 }, (_, index) => note({ id: `n${index}`, start: index + 1, end: index + 1, text: 'y'.repeat(900) }));
    const missing = MAX_COMPILED_CHARS - compileLineAnnotations(notes, []).length;
    expect(missing).toBeGreaterThan(0);
    expect(900 + missing).toBeLessThanOrEqual(MAX_ANNOTATION_CHARS);
    const exact = [...notes.slice(0, -1), { ...notes[notes.length - 1], text: 'y'.repeat(900 + missing) }];
    expect(compileLineAnnotations(exact, []).length).toBe(MAX_COMPILED_CHARS);
    expect(compiledAnnotationsTooLong(exact, [])).toBe(false);
    const over = [...notes.slice(0, -1), { ...notes[notes.length - 1], text: 'y'.repeat(901 + missing) }];
    expect(compiledAnnotationsTooLong(over, [])).toBe(true);
    expect(compiledAnnotationsTooLong([], [])).toBe(false);
  });
});

describe('waivedAnnotations', () => {
  test('extracts review separation waivers from payload objects and JSON in event order', () => {
    const annotations: WaivedAnnotation[] = waivedAnnotations([
      { kind: 'run_created' },
      { kind: 'review_separation_waived', actor: 'human', payload: {
        node_id: 'T1', round: 0, model_key: 'provider/model-a', actor: 'human',
      } },
      { kind: 'review_separation_waived', actor: 'human', payload_json: JSON.stringify({
        node_id: 'M1', round: 2, model_key: 'provider/model-b', actor: 'human',
      }) },
      { kind: 'review_separation_waived', task_id: 'T2', actor: 'human', payload_json: JSON.stringify({
        round: 1, model: 'provider/model-c',
      }) },
    ]);
    expect(annotations).toEqual([
      { node: 'T1', round: 0, model: 'provider/model-a', actor: 'human' },
      { node: 'M1', round: 2, model: 'provider/model-b', actor: 'human' },
      { node: 'T2', round: 1, model: 'provider/model-c', actor: 'human' },
    ]);
  });

  test('ignores malformed, incomplete and unrelated events', () => {
    expect(waivedAnnotations([])).toEqual([]);
    expect(waivedAnnotations([
      { kind: 'review_separation_waived', payload_json: '{not json' },
      { kind: 'review_separation_waived', payload: { node_id: 'T1', round: -1, model_key: 'm', actor: 'human' } },
      { kind: 'review_separation_waived', payload: { node_id: 'T1', round: '0', model_key: 'm', actor: 'human' } },
      { kind: 'review_separation_waived', payload: { node_id: 'T1', round: 0, actor: 'human' } },
      { kind: 'review_separation_waived', payload: { node_id: 'T1', round: 0, model_key: 'm' } },
    ])).toEqual([]);
  });
});

describe('drafts in local storage', () => {
  test('are keyed by run and carry the result commit', () => {
    const storage = memoryStorage();
    expect(writeDraft(storage, { workspace: WS, runId: 'run-1', headSha: HEAD }, [note()])).toBe(true);
    expect(draftKey(WS, 'run-1')).toBe('vibebaton.signoff.annotations.v2:D%3A%5CProjects%5Cdemo:run-1');
    expect(JSON.parse(storage.data.get(draftKey(WS, 'run-1'))!)).toEqual({ head_sha: HEAD, annotations: [note()] });
    expect(readDraft(storage, { workspace: WS, runId: 'run-1', headSha: HEAD })).toEqual([note()]);
  });

  test('a draft saved for another result commit is dropped', () => {
    const storage = memoryStorage();
    writeDraft(storage, { workspace: WS, runId: 'run-1', headSha: OTHER_HEAD }, [note()]);
    expect(readDraft(storage, { workspace: WS, runId: 'run-1', headSha: HEAD })).toEqual([]);
    expect(storage.data.has(draftKey(WS, 'run-1'))).toBe(false);
  });

  test('an empty list removes the draft; damaged entries are skipped', () => {
    const storage = memoryStorage({
      [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: HEAD, annotations: [
        note(), { ...note({ id: 'bad' }), side: 'left' }, { ...note({ id: 'bad2' }), start: 0 },
        note({ id: 'bad3', start: 9, end: 3 }), note({ id: 'bad4', text: '  ' }), 'junk', null,
      ] }),
      [draftKey(WS, 'run-2')]: '{not json',
    });
    expect(readDraft(storage, { workspace: WS, runId: 'run-1', headSha: HEAD })).toEqual([note()]);
    expect(readDraft(storage, { workspace: WS, runId: 'run-2', headSha: HEAD })).toEqual([]);
    writeDraft(storage, { workspace: WS, runId: 'run-1', headSha: HEAD }, []);
    expect(storage.data.has(draftKey(WS, 'run-1'))).toBe(false);
  });

  test('are kept apart by project and by run, whatever the names contain', () => {
    const storage = memoryStorage();
    const scopes = [[WS, 'run-1'], ['/other', 'run-1'], [WS, 'run-2'], ['/a', 'b:c'], ['/a:b', 'c']]
      .map(([workspace, runId]) => ({ workspace, runId, headSha: HEAD }));
    scopes.forEach((scope, index) => writeDraft(storage, scope, [note({ id: `n${index}` })]));
    expect(scopes.map((scope) => readDraft(storage, scope)?.map(({ id }) => id))).toEqual([['n0'], ['n1'], ['n2'], ['n3'], ['n4']]);
  });

  describe('saved before notes were kept per project', () => {
    const LEGACY = 'vibebaton.signoff.annotations.v1:run-1';
    const scope = { workspace: WS, runId: 'run-1', headSha: HEAD };
    const legacy = (headSha: string) => memoryStorage({ [LEGACY]: JSON.stringify({ head_sha: headSha, annotations: [note()] }) });

    test('move to the project\'s key, for that project alone', () => {
      const storage = legacy(HEAD);
      expect(readDraft(storage, scope)).toEqual([note()]);
      expect([...storage.data.keys()]).toEqual([draftKey(WS, 'run-1')]);
      expect(readDraft(storage, { ...scope, workspace: '/other' })).toEqual([]);
    });

    test('stay under the old key, and are still used, when the new key cannot be written', () => {
      const storage = { ...legacy(HEAD), setItem: vi.fn(() => { throw new Error('quota'); }) };
      expect(readDraft(storage, scope)).toEqual([note()]);
      expect([...storage.data.keys()]).toEqual([LEGACY]);
      // Removing the last note must not bring the old copy back.
      expect(writeDraft(storage, scope, [])).toBe(true);
      expect(readDraft(storage, scope)).toEqual([]);
    });

    test('are ignored for another result commit, and never replace a draft under the new key', () => {
      const other = legacy(OTHER_HEAD);
      expect(readDraft(other, scope)).toEqual([]);
      expect([...other.data.keys()]).toEqual([LEGACY]);
      const both = legacy(HEAD);
      both.data.set(draftKey(WS, 'run-1'), JSON.stringify({ head_sha: HEAD, annotations: [note({ id: 'new' })] }));
      expect(readDraft(both, scope)?.map(({ id }) => id)).toEqual(['new']);
    });
  });

  test('a storage that is missing or throws reports failure and never throws', () => {
    const broken: DraftStorage = {
      getItem: () => { throw new Error('denied'); },
      setItem: () => { throw new Error('quota'); },
      removeItem: () => { throw new Error('denied'); },
    };
    expect(readDraft(broken, { workspace: WS, runId: 'run-1', headSha: HEAD })).toBeNull();
    expect(writeDraft(broken, { workspace: WS, runId: 'run-1', headSha: HEAD }, [note()])).toBe(false);
    expect(readDraft(null, { workspace: WS, runId: 'run-1', headSha: HEAD })).toBeNull();
    expect(writeDraft(null, { workspace: WS, runId: 'run-1', headSha: HEAD }, [note()])).toBe(false);
  });
});

describe('useSignoffAnnotations', () => {
  let controller: SignoffAnnotationsController;
  let options: SignoffAnnotationsOptions;
  let renders = 0;

  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
  });

  /** Without `storage` the window has no localStorage, as in the sign-off tests. */
  async function mountAnnotations(initial: SignoffAnnotationsOptions, storage?: object) {
    options = initial;
    function Probe() { renders += 1; controller = useSignoffAnnotations(options); return null; }
    const { render } = await mount(createElement(Probe), {
      setup: ({ win }) => { Object.assign(win, { localStorage: storage }); },
    });
    return async (next: Partial<SignoffAnnotationsOptions> = {}) => {
      options = { ...options, ...next };
      await render(createElement(Probe));
    };
  }

  const draft = { path: 'src/a.py', side: 'new' as const, start: 3, end: 3, quote: '+x' };

  test('never touches storage while disabled', async () => {
    const storage = memoryStorage({ [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: HEAD, annotations: [note()] }) });
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: false }, storage);
    expect(controller.annotations).toEqual([]);
    await act(async () => controller.add({ ...draft, text: 'ignored' }));
    expect(controller.annotations).toEqual([]);
    for (const method of [storage.getItem, storage.setItem, storage.removeItem]) expect(method).not.toHaveBeenCalled();
  });

  test('restores a saved draft, saves each change and survives a refresh', async () => {
    const storage = memoryStorage({ [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: HEAD, annotations: [note()] }) });
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    expect(controller.annotations).toEqual([note()]);
    expect(controller.storageAvailable).toBe(true);

    await act(async () => controller.add({ ...draft, text: '  Rename this.  ' }));
    expect(controller.annotations).toHaveLength(2);
    const added = controller.annotations[1];
    expect(added).toMatchObject({ ...draft, text: 'Rename this.' });
    expect(added.id).not.toBe(note().id);
    await act(async () => controller.update(added.id, 'Rename this function.'));
    await act(async () => controller.remove(note().id));
    expect(controller.annotations).toEqual([{ ...added, text: 'Rename this function.' }]);
    expect(JSON.parse(storage.data.get(draftKey(WS, 'run-1'))!).annotations).toEqual(controller.annotations);

    unmountAll();
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    expect(controller.annotations).toEqual([{ ...added, text: 'Rename this function.' }]);

    await act(async () => controller.clear());
    expect(controller.annotations).toEqual([]);
    expect(storage.data.has(draftKey(WS, 'run-1'))).toBe(false);
  });

  test('clearing after the run stops being revisable still removes the saved draft', async () => {
    const storage = memoryStorage({ [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: HEAD, annotations: [note()] }) });
    const render = await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    await render({ enabled: false });
    await act(async () => controller.clear());
    expect(storage.data.has(draftKey(WS, 'run-1'))).toBe(false);
    expect(controller.annotations).toEqual([]);
  });

  test('clear() removes the saved draft at once, even when the page goes away in the same update', async () => {
    const storage = memoryStorage({ [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: HEAD, annotations: [note()] }) });
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    act(() => {
      controller.clear();
      unmountAll();
    });
    expect(storage.data.has(draftKey(WS, 'run-1'))).toBe(false);
  });

  test('clear() leaves storage alone when the notes were never loaded', async () => {
    const storage = memoryStorage({ [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: HEAD, annotations: [note()] }) });
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: false }, storage);
    await act(async () => controller.clear());
    expect(storage.removeItem).not.toHaveBeenCalled();
    expect(storage.data.has(draftKey(WS, 'run-1'))).toBe(true);
  });

  test('a storage that refuses removal does not break clear()', async () => {
    const storage = { ...memoryStorage({ [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: HEAD, annotations: [note()] }) }),
      removeItem: vi.fn((_key: string) => { throw new Error('denied'); }) };
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    await act(async () => controller.clear());
    expect(storage.removeItem.mock.calls).toEqual([[draftKey(WS, 'run-1')], [draftKey(WS, 'run-1', EDITS_PREFIX)]]);
    expect(controller.annotations).toEqual([]);
  });

  test('a draft for another result commit is dropped', async () => {
    const storage = memoryStorage({ [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: OTHER_HEAD, annotations: [note()] }) });
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    expect(controller.annotations).toEqual([]);
    expect(storage.data.has(draftKey(WS, 'run-1'))).toBe(false);
  });

  test('without storage the notes stay in memory and say so', async () => {
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true });
    expect(controller.storageAvailable).toBe(false);
    await act(async () => controller.add({ ...draft, text: 'Kept in memory.' }));
    expect(controller.annotations.map(({ text }) => text)).toEqual(['Kept in memory.']);

    const throwing = { getItem: () => { throw new Error('denied'); }, setItem: vi.fn(), removeItem: vi.fn() };
    unmountAll();
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, throwing);
    expect(controller.storageAvailable).toBe(false);
  });

  test('a write that fails switches to memory without losing the note', async () => {
    const storage = { ...memoryStorage(), setItem: vi.fn(() => { throw new Error('quota'); }) };
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    expect(controller.storageAvailable).toBe(true);
    await act(async () => controller.add({ ...draft, text: 'Still here.' }));
    expect(controller.storageAvailable).toBe(false);
    expect(controller.annotations).toHaveLength(1);
  });

  test('turned off, the notes stay readable but cannot change; turned on again, storage is not read again', async () => {
    const storage = memoryStorage();
    const render = await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    await act(async () => controller.add({ ...draft, text: 'Survives a busy moment.' }));
    const saved = controller.annotations;
    const writes = storage.setItem.mock.calls.length;
    const reads = storage.getItem.mock.calls.length;
    await render({ enabled: false });
    expect(controller.annotations).toEqual(saved);
    await act(async () => controller.add({ ...draft, text: 'Ignored.' }));
    await act(async () => controller.update(saved[0].id, 'Ignored.'));
    await act(async () => controller.remove(saved[0].id));
    expect(controller.annotations).toEqual(saved);
    expect(storage.setItem).toHaveBeenCalledTimes(writes);
    expect(storage.removeItem).not.toHaveBeenCalled();
    await render({ enabled: true });
    expect(controller.annotations.map(({ text }) => text)).toEqual(['Survives a busy moment.']);
    expect(storage.getItem).toHaveBeenCalledTimes(reads);
  });

  test('holds at most 100 notes of at most 2,000 characters each', async () => {
    expect([MAX_ANNOTATIONS, MAX_ANNOTATION_CHARS, MAX_COMPILED_CHARS]).toEqual([100, 2000, 40000]);
    const full = Array.from({ length: MAX_ANNOTATIONS }, (_, index) => note({ id: `n${index}`, start: index + 1, end: index + 1 }));
    const storage = memoryStorage({ [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: HEAD, annotations: full }) });
    await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    expect(controller.annotations).toHaveLength(MAX_ANNOTATIONS);
    expect(controller.limitReached).toBe(true);
    await act(async () => controller.add({ ...draft, text: 'One too many.' }));
    expect(controller.annotations).toHaveLength(MAX_ANNOTATIONS);

    await act(async () => controller.remove('n0'));
    expect(controller.limitReached).toBe(false);
    await act(async () => controller.add({ ...draft, text: 'x'.repeat(MAX_ANNOTATION_CHARS + 1) }));
    await act(async () => controller.add({ ...draft, text: '   ' }));
    expect(controller.annotations).toHaveLength(MAX_ANNOTATIONS - 1);
    await act(async () => controller.update('n1', 'y'.repeat(MAX_ANNOTATION_CHARS + 1)));
    expect(controller.annotations.find(({ id }) => id === 'n1')?.text).toBe(note().text);
    await act(async () => controller.add({ ...draft, text: 'x'.repeat(MAX_ANNOTATION_CHARS) }));
    expect(controller.annotations).toHaveLength(MAX_ANNOTATIONS);
  });

  test('switching runs reads that run\'s own draft', async () => {
    const storage = memoryStorage({
      [draftKey(WS, 'run-1')]: JSON.stringify({ head_sha: HEAD, annotations: [note({ id: 'one' })] }),
      [draftKey(WS, 'run-2')]: JSON.stringify({ head_sha: OTHER_HEAD, annotations: [note({ id: 'two' })] }),
    });
    const render = await mountAnnotations({ workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true }, storage);
    expect(controller.annotations.map(({ id }) => id)).toEqual(['one']);
    await render({ runId: 'run-2', headSha: OTHER_HEAD });
    expect(controller.annotations.map(({ id }) => id)).toEqual(['two']);
  });

  describe('unsaved edits', () => {
    const on = { workspace: WS, runId: 'run-1', headSha: HEAD, enabled: true };
    const editsKey = draftKey(WS, 'run-1', EDITS_PREFIX);
    const edit = (overrides: Partial<PendingEdit> = {}): PendingEdit => ({ ...draft, id: null, text: ' half a thou', ...overrides });

    test('come back as typed after a remount, one per place, the last written first', async () => {
      const storage = memoryStorage();
      await mountAnnotations(on, storage);
      const long = edit({ start: 9, end: 12, text: 'x'.repeat(MAX_ANNOTATION_CHARS + 1) });
      const all = [edit(), edit({ side: 'old' }), edit({ path: 'src/b.py' }), long, edit({ id: 'a1', text: 'reworded' })];
      for (const item of all) controller.writeEdit(item);
      controller.writeEdit(edit({ text: 'half a thought ' }));
      unmountAll();
      await mountAnnotations(on, storage);
      expect(controller.latestEdit()).toEqual(edit({ text: 'half a thought ' }));
      expect(controller.readEdit(edit())?.text).toBe('half a thought ');
      for (const item of all.slice(1)) expect(controller.readEdit(item)).toEqual(item);
      // A note's edit is found by its id alone.
      expect(controller.readEdit(edit({ id: 'a1', start: 50, end: 50 }))?.text).toBe('reworded');

      controller.removeEdit(edit());
      controller.writeEdit({ ...long, text: ' \n ' });
      expect(controller.readEdit(edit())).toBeNull();
      expect(controller.readEdit(long)).toBeNull();
      expect(controller.latestEdit()?.id).toBe('a1');
      expect(JSON.parse(storage.data.get(editsKey)!).annotations).toHaveLength(3);
    });

    test('never render the hook, also when the storage refuses them', async () => {
      for (const storage of [memoryStorage(), { ...memoryStorage(), setItem: () => { throw new Error('quota'); } }, undefined]) {
        await mountAnnotations(on, storage);
        const before = renders;
        await act(async () => {
          controller.writeEdit(edit({ text: 'a' }));
          controller.writeEdit(edit({ text: 'ab' }));
          controller.writeEdit(edit({ id: 'a1' }));
          controller.removeEdit(edit({ id: 'a1' }));
        });
        expect(renders).toBe(before);
        expect(controller.latestEdit()?.text).toBe('ab');
        unmountAll();
      }
    });

    test('are kept apart by project and by run', async () => {
      const storage = memoryStorage();
      const render = await mountAnnotations(on, storage);
      controller.writeEdit(edit());
      await act(async () => controller.add({ ...draft, text: 'A note.' }));
      for (const other of [{ workspace: '/other' }, { workspace: WS, runId: 'run-2' }]) {
        await render(other);
        expect(controller.latestEdit()).toBeNull();
        expect(controller.annotations).toEqual([]);
      }
      await render({ runId: 'run-1' });
      expect(controller.latestEdit()).toEqual(edit());
      expect(controller.annotations).toHaveLength(1);
    });

    test('that are damaged, invalid or for another result commit are dropped', async () => {
      const saved = (headSha: string, annotations: unknown) => JSON.stringify({ head_sha: headSha, annotations });
      for (const raw of ['{not json', 'null', saved(OTHER_HEAD, [edit()]), saved(HEAD, 'junk'),
        saved(HEAD, [null, 7, edit({ text: '  ' }), edit({ start: 0 }), { ...edit(), id: 3 }, { ...edit(), side: 'left' }])]) {
        const storage = memoryStorage({ [editsKey]: raw });
        await mountAnnotations(on, storage);
        expect(controller.latestEdit()).toBeNull();
        controller.writeEdit(edit());
        expect(controller.latestEdit()).toEqual(edit());
        unmountAll();
      }
    });

    test('stay in memory when the storage throws', async () => {
      const deny = () => { throw new Error('denied'); };
      await mountAnnotations(on, { getItem: deny, setItem: deny, removeItem: deny });
      controller.writeEdit(edit());
      expect(controller.readEdit(edit())).toEqual(edit());
      await act(async () => controller.clear());
      expect(controller.latestEdit()).toBeNull();
    });

    test('are neither read nor written while disabled, but what is in memory stays readable', async () => {
      const storage = memoryStorage({ [editsKey]: JSON.stringify({ head_sha: HEAD, annotations: [edit()] }) });
      const render = await mountAnnotations({ ...on, enabled: false }, storage);
      controller.writeEdit(edit({ text: 'ignored' }));
      controller.removeEdit(edit());
      expect(controller.latestEdit()).toBeNull();
      for (const method of [storage.getItem, storage.setItem, storage.removeItem]) expect(method).not.toHaveBeenCalled();
      await render({ enabled: true });
      await render({ enabled: false });
      controller.writeEdit(edit({ text: 'ignored' }));
      expect(controller.latestEdit()).toEqual(edit());
      expect(storage.setItem).not.toHaveBeenCalled();
    });

    test('go with the notes on clear()', async () => {
      const storage = memoryStorage();
      await mountAnnotations(on, storage);
      controller.writeEdit(edit());
      await act(async () => controller.add({ ...draft, text: 'A note.' }));
      expect(storage.data.size).toBe(2);
      await act(async () => controller.clear());
      expect(storage.data.size).toBe(0);
      expect(controller.annotations).toEqual([]);
      expect(controller.latestEdit()).toBeNull();
    });

    test.each([['with', true], ['without', false]])(
      'and notes made before the project is known move to it, %s storage', async (_name, stored) => {
        const storage = stored ? memoryStorage() : undefined;
        if (storage) {
          writeDraft(storage, on, [note({ id: 'earlier' })]);
          writeDraft(storage, on, [edit({ start: 1, end: 1 })], EDITS_PREFIX);
        }
        const render = await mountAnnotations({ ...on, workspace: '' }, storage);
        await act(async () => controller.add({ ...draft, text: 'Made early.' }));
        controller.writeEdit(edit());
        // Becoming known while the page is busy must not hide or lose anything either.
        await render({ workspace: WS, enabled: false });
        expect(controller.annotations.map(({ text }) => text)).toEqual(['Made early.']);
        expect(controller.latestEdit()).toEqual(edit());
        await render({ enabled: true });
        expect(controller.annotations.map(({ text }) => text)).toEqual(stored ? [note().text, 'Made early.'] : ['Made early.']);
        expect(controller.latestEdit()).toEqual(edit());
        if (!storage) return;
        expect(controller.readEdit(edit({ start: 1, end: 1 }))).not.toBeNull();
        expect([...storage.data.keys()].sort()).toEqual([draftKey(WS, 'run-1'), editsKey].sort());
        expect(readDraft(storage, on)).toEqual(controller.annotations);
      });

    test('staged by the assistant reach only the matching page and keep all other text', async () => {
      const storage = memoryStorage();
      const render = await mountAnnotations(on, storage);
      controller.writeEdit(edit({ text: 'Mine' }));
      controller.writeEdit(edit({ start: 9, end: 9, text: 'Other' }));
      const stage = (scope: object, text = 'Suggested') => act(async () => {
        expect(stageAssistantSignoffEdit({ ...on, ...scope }, edit({ text }))).toBe(true);
      });
      await stage({});
      await stage({});
      expect(controller.stagedEdits).toBe(2);
      expect(controller.latestEdit()?.text).toBe('Mine\n\nSuggested');
      expect(controller.readEdit(edit({ start: 9, end: 9 }))?.text).toBe('Other');
      expect(JSON.parse(storage.data.get(editsKey)!).annotations).toHaveLength(2);
      const saved = storage.data.get(editsKey);
      await stage({ workspace: '/other' });
      expect(storage.data.get(editsKey)).toBe(saved);
      await stage({ headSha: OTHER_HEAD });
      await render({ enabled: false });
      await stage({});
      expect(controller.stagedEdits).toBe(2);
      const remove = vi.spyOn(window, 'removeEventListener');
      unmountAll();
      expect(remove).toHaveBeenCalledWith('vibebaton:signoff-draft-updated', expect.any(Function));
    });

    test('are not staged without a full scope, a valid edit and a working storage', async () => {
      const storage = memoryStorage();
      await mountAnnotations(on, storage);
      const dispatch = vi.spyOn(window, 'dispatchEvent');
      for (const scope of [{ workspace: '' }, { runId: '' }, { headSha: '' }]) {
        expect(stageAssistantSignoffEdit({ ...on, ...scope }, edit())).toBe(false);
      }
      expect(stageAssistantSignoffEdit(on, edit({ start: 0 }))).toBe(false);
      expect(storage.data.size).toBe(0);
      storage.setItem.mockImplementation(() => { throw new Error('quota'); });
      expect(stageAssistantSignoffEdit(on, edit())).toBe(false);
      Object.assign(window, { localStorage: undefined });
      expect(stageAssistantSignoffEdit(on, edit())).toBe(false);
      expect(dispatch).not.toHaveBeenCalled();
    });

    test('never leak via shared v1 key when workspace is unknown', async () => {
      const storage = memoryStorage();
      await mountAnnotations({ ...on, workspace: '' }, storage);
      controller.writeEdit(edit({ text: 'secret draft' }));
      expect(storage.data.has(draftKey('', 'run-1', EDITS_PREFIX))).toBe(false);
      unmountAll();
      await mountAnnotations({ ...on, workspace: '/other' }, storage);
      expect(controller.latestEdit()).toBeNull();
    });
  });
});
