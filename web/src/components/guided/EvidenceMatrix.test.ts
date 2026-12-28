import { receiptCases } from './gateReceipt.testSupport';
import { act, createElement, type ReactElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type { EvidenceCriterion, GateReceipt, RunEvidenceResponse } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { mount, unmountAll } from '../../testSupport/reactDom';
import { EvidenceMatrix, EvidenceTable, criteriaChangeNote, evidenceCell, plainCriterionDescription } from './EvidenceMatrix';
import signOffSource from './GuidedSignOffPanel.tsx?raw';
import workbenchSource from './GuidedWorkbench.tsx?raw';

function receipt(eventId: number, command: string, exitCode: number, more: Partial<GateReceipt> = {}): GateReceipt {
  return { event_id: eventId, scope: 'milestone', target_id: 'M1', command, exit_code: exitCode, passed: exitCode === 0,
    duration_sec: 0.2, output_tail: `output of ${command}`, created_at: eventId, ...more };
}
function criterion(index: number, text: string, more: Partial<EvidenceCriterion> = {}): EvidenceCriterion {
  return { index, text, state: 'not_linked', result: null, receipts: [], files: [], ...more };
}
function evidence(more: Partial<RunEvidenceResponse> = {}): RunEvidenceResponse {
  const criteria = more.criteria ?? [];
  return { run_id: 'r1', rfc_available: true, criteria, run_level_receipts: [],
    summary: { criteria: criteria.length, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 0 }, ...more };
}
const text = (html: string) => html.replace(/<[^>]+>/g, ' ').replace(/&#x27;/g, "'").replace(/\s+/g, ' ');
const draw = (value: RunEvidenceResponse, locale: 'en' | 'zh' = 'en') =>
  renderToStaticMarkup(createElement(EvidenceTable, { evidence: value, locale }));
/** The cell state each row carries, in row order. */
const cells = (html: string) => [...html.matchAll(/<tr data-criterion="(\d+)" data-cell="([a-z_]+)"/g)].map((m) => `${m[1]}:${m[2]}`);

const ROWS = [
  criterion(1, '`python hello.py` prints the greeting.', { state: 'receipt', result: 'passed', receipts: [receipt(5, 'python hello.py', 0)] }),
  criterion(2, 'hello.py is the only file that changes.', { state: 'files_only', files: ['hello.py'] }),
  criterion(3, 'The greeting reads well to a person.'),
  criterion(4, '`npm test` passes.', { state: 'receipt', result: 'failed', receipts: [receipt(6, 'npm test', 2)] }),
];

describe('evidenceCell', () => {
  test.each(receiptCases)('%s receipt', (_, receipts, state, flag) => {
    const row = criterion(1, 'test', { receipts, state: 'receipt', result: 'passed' });
    expect(evidenceCell(row)).toBe(`receipt_${state}`);
    const html = draw(evidence({ criteria: [row] }));
    expect(html.match(/data-passed="([^"]+)"/)?.[1]).toBe(flag);
  });
  test('a row is passed only with a receipt whose latest result has exit code 0', () => {
    expect(ROWS.map(evidenceCell)).toEqual(['receipt_passed', 'files_only', 'not_linked', 'receipt_failed']);
    // The latest receipt of a command decides: failed then fixed is passed, passed then broken is failed.
    expect(evidenceCell(criterion(1, 'x', { state: 'receipt', result: 'passed',
      receipts: [receipt(1, 'make check', 1), receipt(2, 'make check', 0)] }))).toBe('receipt_passed');
    expect(evidenceCell(criterion(1, 'x', { state: 'receipt', result: 'failed',
      receipts: [receipt(1, 'make check', 0), receipt(2, 'make check', 2)] }))).toBe('receipt_failed');
  });

  test('nothing but a receipt with exit code 0 can make a row passed', () => {
    // A result that says passed without any receipt, with a failing receipt, or on a row with only files.
    expect(evidenceCell(criterion(1, 'x', { state: 'receipt', result: 'passed', receipts: [] }))).toBe('not_linked');
    expect(evidenceCell(criterion(1, 'x', { state: 'receipt', result: 'passed',
      receipts: [receipt(1, 'npm test', 1, { passed: true })] }))).toBe('receipt_failed');
    expect(evidenceCell(criterion(1, 'x', { state: 'files_only', result: 'passed', files: ['a.py'] }))).toBe('files_only');
    expect(evidenceCell(criterion(1, 'x', { state: 'not_linked', result: 'passed' }))).toBe('not_linked');
  });
});

describe('the Sign-Off evidence matrix', () => {
  test('every criterion is one row with one of the three states, and only receipts count in the summary', () => {
    const html = draw(evidence({ criteria: ROWS, run_level_receipts: [receipt(7, 'git status --short', 0)] }));
    expect(cells(html)).toEqual(['1:receipt_passed', '2:files_only', '3:not_linked', '4:receipt_failed']);
    const copy = MESSAGES.en.guided.evidence;
    const shown = text(html);
    expect(shown).toContain('1 of 4 criteria have a gate receipt that passed; 1 have a gate receipt that failed');
    for (const state of [copy.states.receipt_passed, copy.states.receipt_failed, copy.states.files_only, copy.states.not_linked]) expect(shown).toContain(state);
    // Changed files and a missing link say so in words and carry no pass mark.
    expect(shown).toContain(copy.filesOnlyNote);
    expect(shown).toContain(copy.notLinkedNote);
    const row = (index: number) => html.split('<tr data-criterion=')[index].split('</tr>')[0];
    expect(row(2)).not.toContain('evidence-matrix__pass');
    expect(row(3)).not.toContain('evidence-matrix__pass');
    expect(text(row(3))).not.toMatch(/passed/i);
    // A receipt opens to its command, exit code and output.
    expect(text(row(1))).toContain('python hello.py');
    expect(text(row(1))).toContain('exit code 0');
    expect(text(row(1))).toContain('output of python hello.py');
    expect(text(row(4))).toContain('exit code 2');
    expect(row(4)).toContain('evidence-matrix__fail');
    expect(text(row(2))).toContain('hello.py');
  });

  test('receipts no criterion names are listed as run-level receipts, never attached to a row', () => {
    const html = draw(evidence({ criteria: [ROWS[2]], run_level_receipts: [receipt(7, 'git status --short', 0), receipt(8, 'npm run lint', 1)] }));
    expect(cells(html)).toEqual(['3:not_linked']);
    const runLevel = html.split('data-field="run-level"')[1];
    expect(text(runLevel)).toContain(MESSAGES.en.guided.evidence.runLevel);
    expect(text(runLevel)).toContain('git status --short');
    expect(text(runLevel)).toContain('npm run lint');
    expect([...runLevel.matchAll(/data-passed="(true|false)"/g)].map((m) => m[1])).toEqual(['true', 'false']);
    expect(text(html)).toContain('0 of 1 criteria have a gate receipt that passed');
  });

  test('a run without receipts shows no pass anywhere and says so', () => {
    const html = draw(evidence({ criteria: [ROWS[1], ROWS[2]] }));
    expect(cells(html)).toEqual(['2:files_only', '3:not_linked']);
    expect(text(html)).toContain(MESSAGES.en.guided.evidence.noReceiptsAtAll);
    expect(text(html)).toContain('0 of 2 criteria have a gate receipt that passed');
    expect(html).not.toContain('evidence-matrix__pass');
    expect(html).not.toContain('data-cell="receipt_passed"');
  });

  test('a revision whose blueprint repeats the numbering keeps every row', () => {
    // The snapshot of a child run holds the earlier blueprint and the revised one; both sets of criteria are shown.
    const html = draw(evidence({ criteria: [ROWS[0], ROWS[2], { ...ROWS[0], text: 'revised' }, { ...ROWS[2], text: 'revised too' }] }));
    expect(cells(html)).toEqual(['1:receipt_passed', '3:not_linked', '1:receipt_passed', '3:not_linked']);
    expect(text(html)).toContain('2 of 4 criteria have a gate receipt that passed');
  });

  test('no criteria and an unreadable blueprint each say what is missing', () => {
    expect(text(draw(evidence()))).toContain(MESSAGES.en.guided.evidence.noCriteria);
    expect(text(draw(evidence({ rfc_available: false })))).toContain(MESSAGES.en.guided.evidence.noRfc);
  });

  test('the Chinese copy names the same three states', () => {
    const shown = text(draw(evidence({ criteria: ROWS }), 'zh'));
    for (const label of ['门禁回执：通过', '门禁回执：失败', '仅有改动文件', '未关联', '运行级回执']) expect(shown).toContain(label);
    expect(shown).toContain('共 4 条验收条件：1 条门禁通过，1 条门禁失败');
  });

  test('receipt targets keep their identifier in Chinese and name milestones, tasks and the final gate', () => {
    const targets = ['final', 'M1', 'T1', 'M1-T1', 'custom-target'];
    const rows = targets.map((target, index) => criterion(index + 1, `gate ${index + 1}`, {
      state: 'receipt',
      result: 'passed',
      receipts: [receipt(index + 1, `command ${index + 1}`, 0, { target_id: target })],
    }));
    const shown = text(draw(evidence({ criteria: rows }), 'zh'));
    expect(shown).toContain('验收');
    expect(shown).toContain('里程碑 1');
    expect(shown).toContain('任务 1');
    expect(shown).toContain('1 / 1');
    expect(shown).toContain('custom-target');
    expect(shown).not.toContain('undefined');
  });
});

describe('loading the matrix', () => {
  test('reads the evidence of the shown run, again when its status changes, and offers a retry on failure', async () => {
    const loader = vi.fn(async (runId: string) => evidence({ run_id: runId, criteria: [ROWS[0]] }));
    const matrix = (runId: string, runStatus: string) => createElement(EvidenceMatrix, { runId, runStatus, locale: 'en', loader });
    const { container, render } = await mount(matrix('r1', 'READY_FOR_FINAL_GATE'));
    expect(loader.mock.calls).toEqual([['r1']]);
    expect(container.textContent).toContain('Gate receipt: passed');
    await render(matrix('r1', 'COMPLETED'));
    expect(loader).toHaveBeenCalledTimes(2);
    loader.mockRejectedValueOnce(new Error('offline'));
    await render(matrix('r2', 'COMPLETED'));
    expect(loader).toHaveBeenLastCalledWith('r2');
    // Another run's rows never stand in while this run's evidence is missing.
    expect(container.textContent).toContain(MESSAGES.en.guided.evidence.failed);
    expect(container.textContent).not.toContain('Gate receipt: passed');
  });

  test('switching evidence loader for the same run clears stale data while pending, ignores late responses, and never falls back on failure', async () => {
    const deferred = <T,>() => {
      let resolve!: (value: T) => void;
      let reject!: (reason?: unknown) => void;
      const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
      return { promise, resolve, reject };
    };
    const fromSource = (name: string) => evidence({
      run_id: 'run-42',
      criteria: [criterion(1, `${name} criterion`, { state: 'files_only', files: [`${name}.ts`] })],
      file_tasks: { [`${name}.ts`]: ['T1'] },
    });

    const loaderA = vi.fn(async () => fromSource('Alpha'));
    const pendingB = deferred<RunEvidenceResponse>();
    const loaderB = vi.fn(() => pendingB.promise);
    const matrix = (loader: (runId: string) => Promise<RunEvidenceResponse>) =>
      createElement(EvidenceMatrix, { runId: 'run-42', runStatus: 'READY_FOR_FINAL_GATE', locale: 'en', loader });

    const { container, render } = await mount(matrix(loaderA));
    expect(container.textContent).toContain('Alpha.ts');

    // Pending switch to a new source with the same runId must not retain old files or criteria.
    await render(matrix(loaderB));
    expect(container.textContent).toContain(MESSAGES.en.guided.evidence.loading);
    expect(container.textContent).not.toContain('Alpha.ts');
    expect(container.textContent).not.toContain('Alpha criterion');

    // Failure on the new source must show the error state and never fall back to the old source.
    await act(async () => { pendingB.reject(new Error('offline')); });
    expect(container.textContent).toContain(MESSAGES.en.guided.evidence.failed);
    expect(container.textContent).not.toContain('Alpha.ts');

    // Late resolve and late reject from an earlier source cannot overwrite the current source.
    const lateResolve = deferred<RunEvidenceResponse>();
    const lateReject = deferred<RunEvidenceResponse>();
    const current = deferred<RunEvidenceResponse>();
    await render(matrix(vi.fn(() => lateResolve.promise)));
    await render(matrix(vi.fn(() => lateReject.promise)));
    await render(matrix(vi.fn(() => current.promise)));
    await act(async () => { lateResolve.resolve(fromSource('Alpha')); });
    await act(async () => { lateReject.reject(new Error('stale failure')); });
    expect(container.textContent).toContain(MESSAGES.en.guided.evidence.loading);
    expect(container.textContent).not.toContain('Alpha.ts');
    expect(container.textContent).not.toContain(MESSAGES.en.guided.evidence.failed);

    await act(async () => { current.resolve(fromSource('Beta')); });
    expect(container.textContent).toContain('Beta.ts');
    expect(container.textContent).not.toContain('Alpha.ts');
  });

  test('same-source refresh via binding confirmation keeps current evidence visible until updated', async () => {
    let resolveRefresh!: (value: RunEvidenceResponse) => void;
    const initial = evidence({
      run_id: 'run-42',
      criteria: [criterion(1, 'The import works.', {
        state: 'files_only',
        files: ['keep.ts'],
        proposal: { gate_commands: [CHECK], source: 'model_proposed' },
      })],
    });
    const loader = vi.fn<() => Promise<RunEvidenceResponse>>()
      .mockResolvedValueOnce(initial)
      .mockImplementationOnce(() => new Promise((resolve) => { resolveRefresh = resolve; }));
    const onConfirmBinding = vi.fn(async () => {});
    const view = await mountMatrix(createElement(EvidenceMatrix, {
      runId: 'run-42', locale: 'en', loader, onConfirmBinding,
    }));
    expect(view.container.textContent).toContain('keep.ts');

    await view.click(copy.confirmBinding);
    expect(loader).toHaveBeenCalledTimes(2);
    expect(view.container.textContent).toContain('keep.ts');

    await act(async () => {
      resolveRefresh(evidence({
        run_id: 'run-42',
        criteria: [criterion(1, 'The import works.', {
          state: 'bound_not_run',
          files: ['updated.ts'],
          binding: { gate_commands: [CHECK], source: 'human_confirmed', confirmed: true, via: 'launch' },
          missing_commands: [CHECK],
        })],
      }));
    });
    expect(view.container.textContent).toContain('updated.ts');
  });

  test('Sign-Off shows the matrix through the evidence endpoint of the shown run', () => {
    expect(signOffSource).toContain('const receiptStatus = completedResult?.status ?? runStatus;');
    expect(signOffSource).toContain('<EvidenceMatrix runId={runId} runStatus={receiptStatus} locale={locale} loader={evidenceLoader}');
    expect(signOffSource).toContain('receiptRevision={receiptRevision}');
    expect(workbenchSource).toContain("optionalCall(runClient, 'getRunEvidence')");
    expect(workbenchSource).toContain('evidenceLoader={evidenceLoader}');
  });
});

const CHECK = 'python -m unittest discover -s tests';
const copy = MESSAGES.en.guided.evidence;

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function mountMatrix(element: ReactElement) {
  const { container } = await mount(element, { setup: ({ win }) => { Object.assign(win, { matchMedia: () => ({ matches: false }) }); } });
  const click = async (label: string) => {
    const target = container.find('button', (node) => node.textContent.trim() === label);
    expect(target, `button ${label}`).toBeDefined();
    await act(async () => { target!.dispatchEvent(new Event('click', { bubbles: true })); });
  };
  return { container, click };
}

describe('confirmed bindings and rework controls', () => {
  test('a bound but unrun criterion is neutral and is never counted as passed', () => {
    const row = criterion(1, 'The import works.', {
      state: 'bound_not_run',
      result: null,
      source: 'binding',
      binding: { gate_commands: [CHECK], source: 'human_confirmed', confirmed: true, via: 'launch' },
      proposal: null,
      missing_commands: [CHECK],
    });
    expect(evidenceCell(row)).toBe('bound_not_run');
    expect(evidenceCell(criterion(1, 'x', { state: 'bound_not_run', result: 'passed' }))).toBe('bound_not_run');

    const html = draw(evidence({ criteria: [row] }));
    expect(cells(html)).toEqual(['1:bound_not_run']);
    expect(html).not.toContain('evidence-matrix__pass');
    const shown = text(html);
    expect(shown).toContain(copy.states.bound_not_run);
    expect(shown).toContain(copy.boundNotRunNote);
    expect(shown).toContain(copy.boundCommands);
    expect(shown).toContain('0 of 1 criteria have a gate receipt that passed');
  });

  test('an environment error is a neutral cell counted as neither passed nor failed', () => {
    const reason = 'FileNotFoundError: [WinError 2] The system cannot find the file specified';
    const row = criterion(1, 'The import works.', {
      state: 'receipt',
      result: 'environment_error',
      receipts: [receipt(8, 'npm test', 127, { environment_error: reason })],
    });
    expect(evidenceCell(row)).toBe('receipt_environment_error');
    expect(evidenceCell(criterion(1, 'x', { state: 'receipt', result: 'environment_error', receipts: [] }))).toBe('not_linked');

    const html = draw(evidence({
      criteria: [ROWS[0], row],
      summary: { criteria: 2, passed: 1, failed: 0, files_only: 0, not_linked: 0, receipts: 2, environment_error: 1 },
    }));
    expect(cells(html)).toEqual(['1:receipt_passed', '1:receipt_environment_error']);
    const state = /<span[^>]*data-cell="receipt_environment_error"[^>]*>([^<]*)<\/span>/.exec(html);
    expect(state?.[1]).toBe(copy.states.receipt_environment_error);
    const shown = text(html);
    expect(shown).toContain(copy.states.receipt_environment_error);
    expect(shown).toContain(copy.environmentErrorNote);
    expect(shown).toContain(copy.summary(1, 0, 2, 1));
    expect(shown).toContain('Could not run: ' + reason);
    expect(html).not.toContain('exit code 127');

    const chinese = text(draw(evidence({
      criteria: [row],
      summary: { criteria: 1, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 1, environment_error: 1 },
    }), 'zh'));
    expect(chinese).toContain('环境无法运行');
    expect(chinese).toContain('无法运行：' + reason);
  });

  test('a model proposal awaits confirmation, and confirming it calls the host and reloads the evidence', async () => {
    const row = criterion(1, 'The import works.', {
      proposal: { gate_commands: [CHECK], source: 'model_proposed' },
    });
    const loader = vi.fn(async () => evidence({ criteria: [row] }));
    const onConfirmBinding = vi.fn(async () => {});
    const view = await mountMatrix(createElement(EvidenceMatrix, {
      runId: 'r1', locale: 'en', loader, onConfirmBinding,
    }));
    expect(view.container.textContent).toContain(copy.proposalAwaiting);
    expect(view.container.textContent).toContain(CHECK);
    await view.click(copy.confirmBinding);
    expect(onConfirmBinding).toHaveBeenCalledWith({
      criterion_index: 1, criterion_text: 'The import works.', gate_commands: [CHECK],
    });
    expect(loader).toHaveBeenCalledTimes(2);
  });

  test('only a row that did not pass offers a tick, and the rework action waits for a tick', () => {
    const html = renderToStaticMarkup(createElement(EvidenceTable, {
      evidence: evidence({ criteria: ROWS }), locale: 'en', canRevise: true, onRequestChanges: vi.fn(),
    }));
    const row = (index: number) => html.split('<tr data-criterion=')[index].split('</tr>')[0];
    expect(row(1)).not.toContain('type="checkbox"');
    for (const index of [2, 3, 4]) {
      expect(row(index)).toContain('type="checkbox"');
      expect(row(index)).toContain(`aria-label="${copy.tickRow(ROWS[index - 1].index)}"`);
    }
    expect(text(html)).toContain(copy.requestChangesForTicked);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Request changes for the ticked criteria<\/button>/);

    const readOnly = renderToStaticMarkup(createElement(EvidenceTable, {
      evidence: evidence({ criteria: ROWS }), locale: 'en', canRevise: false, onRequestChanges: vi.fn(),
    }));
    expect(text(readOnly)).not.toContain(copy.requestChangesForTicked);
  });

  test('the rework note contains exactly the numbers and texts of the ticked rows', () => {
    expect(criteriaChangeNote([ROWS[1], ROWS[3]], copy.changeNoteHeader))
      .toBe(`${copy.changeNoteHeader}\n2. ${ROWS[1].text}\n4. ${ROWS[3].text}`);
    expect(criteriaChangeNote([ROWS[2]], copy.changeNoteHeader))
      .toBe(`${copy.changeNoteHeader}\n3. ${ROWS[2].text}`);
  });

  test.each(['en', 'zh'] as const)('each changed file opens the task that recorded it in %s', async locale => {
    const onOpenTask = vi.fn();
    const view = await mountMatrix(createElement(EvidenceTable, {
      evidence: evidence({
        criteria: [criterion(2, 'greeting.txt holds one friendly line.', { state: 'files_only', files: ['greeting.txt'] })],
        file_tasks: { 'greeting.txt': ['T1', 'T2'] },
      }),
      locale,
      onOpenTask,
    }));
    const label = MESSAGES[locale].guided.evidence.openTask;
    expect(view.container.textContent).toContain(label(locale === 'en' ? 'T1' : '1'));
    expect(view.container.textContent).toContain(label(locale === 'en' ? 'T2' : '2'));
    await view.click(label(locale === 'en' ? 'T1' : '1'));
    expect(onOpenTask).toHaveBeenCalledWith('T1');
  });

  test('run-level lists start folded, and the heading keeps the count and the failures still standing', () => {
    const heads = (value: Partial<RunEvidenceResponse>, locale: 'en' | 'zh') =>
      [...draw(evidence({ criteria: [ROWS[2]], ...value }), locale)
        .matchAll(/<details class="evidence-matrix__run-level"([^>]*)><summary>(.*?)<\/summary>/g)].map((m) => {
        expect(m[1]).not.toContain('open');
        return text(m[2]).trim();
      });
    const fixed = [receipt(1, 'npm run lint', 1), receipt(2, 'npm run lint', 0)];
    expect(heads({ run_level_receipts: [...fixed, receipt(3, 'npm test', 1)], run_level_files: ['a.py', 'b.py'] }, 'zh'))
      .toEqual(['运行级回执 (3) 1 条未通过', '运行级改动文件 (2)']);
    expect(heads({ run_level_receipts: fixed }, 'en')).toEqual(['Run-level receipts (2)']);
    // Nothing to fold.
    expect(heads({ run_level_files: [] }, 'en')).toEqual([]);
  });

  test('changed files no criterion cites are listed as run-level changed files', () => {
    const html = draw(evidence({
      criteria: [ROWS[2]],
      run_level_files: ['docs/notes.md', 'src/app.ts'],
    }));
    const shown = text(html);
    expect(shown).toContain(copy.runLevelFiles);
    expect(shown).toContain(copy.runLevelFilesNote);
    expect(shown).toContain('docs/notes.md');
    expect(shown).toContain('src/app.ts');

    const empty = text(draw(evidence({ criteria: [ROWS[2]], run_level_files: [] })));
    expect(empty).toContain(copy.noRunLevelFiles);
  });

  test('an older response without the new fields renders as Phase 2 did', () => {
    const html = draw(evidence({ criteria: ROWS, run_level_receipts: [receipt(7, 'git status --short', 0)] }));
    expect(cells(html)).toEqual(['1:receipt_passed', '2:files_only', '3:not_linked', '4:receipt_failed']);
    expect(text(html)).toContain(copy.runLevel);
    expect(text(html)).toContain('git status --short');
    expect(html).not.toContain('data-cell="bound_not_run"');
  });
});

describe('markdown rendering and plain-language descriptions', () => {
  test('renders inline markdown formatting in acceptance criteria', () => {
    const row = criterion(
      1,
      '**Important**: run `python hello.py` to check *greeting* via [docs](https://example.com/guide).',
    );
    const html = draw(evidence({ criteria: [row] }));
    expect(html).toContain('<strong>Important</strong>');
    expect(html).toContain('<code>python hello.py</code>');
    expect(html).toContain('<em>greeting</em>');
    expect(html).toContain('<a href="https://example.com/guide" target="_blank" rel="noreferrer">docs</a>');
    expect(html).not.toContain('**Important**');
    expect(html).not.toContain('`python hello.py`');
  });

  test('renders multi-line and block markdown criteria using MarkdownView', () => {
    const row = criterion(
      1,
      'Check the output:\n- Line one\n- Line two\n\n```bash\nnpm test\n```',
    );
    const html = draw(evidence({ criteria: [row] }));
    expect(html).toContain('class="markdown-view"');
    expect(html).toContain('<ul><li>Line one</li><li>Line two</li></ul>');
    expect(html).toContain('<pre data-command="true"><code>npm test</code></pre>');
  });

  test.each(['en', 'zh'] as const)('renders the beginner guide inside EvidenceMatrix in %s', async (locale) => {
    const loader = vi.fn(async () => evidence({ criteria: [ROWS[0]] }));
    const view = await mountMatrix(createElement(EvidenceMatrix, {
      runId: 'r1', locale, loader,
    }));
    const guide = view.container.find('p', (node) => node.textContent.includes(MESSAGES[locale].guided.evidence.plainGuide));
    expect(guide).toBeDefined();
  });

  test('provides beginner-friendly plain descriptions for technical criteria and omits them for plain prose', () => {
    const testRow = criterion(1, '运行 `npm test` 并检查 `POST /api/runs` 返回 200，同时修改 `web/src/App.tsx`。', {
      files: ['web/src/App.tsx'],
      receipts: [receipt(1, 'npm test', 0)],
    });
    const zhPlain = plainCriterionDescription(testRow.text, testRow, 'zh');
    expect(zhPlain).toBeTruthy();
    expect(zhPlain).toContain('自动化测试');
    expect(zhPlain).toContain('后台接口');
    expect(zhPlain).toContain('相关文件（App.tsx）');
    expect(zhPlain).not.toContain('`');

    const enRow = criterion(2, 'Run `pytest` and verify `GET /api/health` updates `src/app.py`.', {
      files: ['src/app.py'],
      receipts: [receipt(2, 'pytest', 0)],
    });
    const enPlain = plainCriterionDescription(enRow.text, enRow, 'en');
    expect(enPlain).toBeTruthy();
    expect(enPlain).toContain('automated tests');
    expect(enPlain).toContain('API request');
    expect(enPlain).toContain('file (app.py)');

    expect(plainCriterionDescription('The greeting reads well to a person.', ROWS[2], 'en')).toBeNull();
    expect(plainCriterionDescription('界面文案清晰易懂。', ROWS[2], 'zh')).toBeNull();

    const html = draw(evidence({ criteria: [testRow, ROWS[2]] }), 'zh');
    expect(html).toContain('data-field="plain-description"');
    expect(html).toContain(MESSAGES.zh.guided.evidence.plainLabel);
    const secondRow = html.split('<tr data-criterion=')[2].split('</tr>')[0];
    expect(secondRow).not.toContain('data-field="plain-description"');
  });

  test('prefers the model explanation, shows none while it loads or when none is needed, and drops quote-only rewrites', () => {
    // Wrapping an identifier in quotes is the original again, not an explanation.
    expect(plainCriterionDescription('`cross_review` 为假时调用序列不变。', criterion(1, 'x'), 'zh')).toBeNull();

    const technical = criterion(1, '运行 `npm test` 并检查 `POST /api/runs` 返回 200。', { receipts: [receipt(1, 'npm test', 0)] });
    const plainText = criterion(2, '`cross_review` 为假时调用序列不变。');
    const drawPlain = (plainTexts: ReadonlyMap<string, string> | undefined, plainLoading: boolean) =>
      renderToStaticMarkup(createElement(EvidenceTable, { evidence: evidence({ criteria: [technical, plainText] }),
        locale: 'zh', plainTexts, plainLoading }));
    const plainCount = (html: string) => html.split('data-field="plain-description"').length - 1;

    expect(plainCount(drawPlain(undefined, true))).toBe(0);
    expect(plainCount(drawPlain(undefined, false))).toBe(1);
    const fromModel = drawPlain(new Map([
      [technical.text, '自动化测试全部通过，创建运行的接口能正常应答。'],
      [plainText.text, '关闭交叉复核时，专家小组的做法与上一期完全一样。'],
    ]), false);
    expect(plainCount(fromModel)).toBe(2);
    expect(fromModel).toContain('自动化测试全部通过，创建运行的接口能正常应答。');
    expect(fromModel).not.toContain('后台接口');
    // An empty explanation means the model found nothing to explain: no rough rewrite either.
    expect(plainCount(drawPlain(new Map([[technical.text, ''], [plainText.text, '']]), false))).toBe(0);
  });

  test('renders plain-language state notes for all five states and exit-code hints on receipts', () => {
    const boundRow = criterion(5, 'Run `npm run build`.', {
      state: 'bound_not_run',
      binding: { gate_commands: ['npm run build'], source: 'human_confirmed', confirmed: true, via: 'launch' },
      missing_commands: ['npm run build'],
    });
    const htmlEn = draw(evidence({ criteria: [...ROWS, boundRow] }), 'en');
    const enCopy = MESSAGES.en.guided.evidence;
    for (const note of [
      enCopy.passedNote,
      enCopy.failedNote,
      enCopy.filesOnlyNote,
      enCopy.notLinkedNote,
      enCopy.boundNotRunNote,
    ]) {
      expect(text(htmlEn)).toContain(note);
    }
    expect(text(htmlEn)).toContain(enCopy.exitCodeOkHint);
    expect(text(htmlEn)).toContain(enCopy.exitCodeFailHint);

    const htmlZh = draw(evidence({ criteria: [...ROWS, boundRow] }), 'zh');
    const zhCopy = MESSAGES.zh.guided.evidence;
    for (const note of [
      zhCopy.passedNote,
      zhCopy.failedNote,
      zhCopy.filesOnlyNote,
      zhCopy.notLinkedNote,
      zhCopy.boundNotRunNote,
    ]) {
      expect(text(htmlZh)).toContain(note);
    }
    expect(text(htmlZh)).toContain(zhCopy.exitCodeOkHint);
    expect(text(htmlZh)).toContain(zhCopy.exitCodeFailHint);
  });

  test('run-level receipt grid and receipt items constrain width and wrap long commands', async () => {
    const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');
    const css = readFileSync(new URL('./EvidenceMatrix.css', import.meta.url), 'utf8');
    const runLevel = css.match(/\.evidence-matrix__run-level\s*\{[^}]*\}/)?.[0];
    const receipts = css.match(/\.evidence-matrix__receipts\s*\{[^}]*\}/)?.[0];
    const receiptItem = css.match(/\.evidence-matrix__receipts li\s*\{[^}]*\}/)?.[0];
    const codeRule = css.match(/\.evidence-matrix code,\s*\.evidence-matrix__output\s*\{[^}]*\}/)?.[0];
    expect(runLevel).toBeTruthy();
    expect(receipts).toBeTruthy();
    expect(receiptItem).toBeTruthy();
    expect(codeRule).toBeTruthy();
    expect(runLevel).toContain('grid-template-columns: minmax(0, 1fr)');
    expect(runLevel).toContain('min-width: 0');
    expect(receipts).toContain('grid-template-columns: minmax(0, 1fr)');
    expect(receipts).toContain('min-width: 0');
    expect(receiptItem).toContain('min-width: 0');
    expect(receiptItem).toContain('overflow-wrap: anywhere');
    expect(codeRule).toContain('overflow-wrap: anywhere');
  });
});
