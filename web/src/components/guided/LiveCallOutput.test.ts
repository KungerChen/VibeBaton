import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import type { LiveOutputChunk } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, resolveControlLabelText, TestDocument, type TestElement } from '../../testSupport/reactDom';
import {
  applyLiveChunk, createLiveOutputPoller, EMPTY_LIVE_OUTPUT, LIVE_OUTPUT_MAX_CHARS, LIVE_OUTPUT_POLL_MS, LiveCallOutput,
  LiveCallOutputView, type LiveCallOutputProps, type LiveOutputView,
} from './LiveCallOutput';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const EN = MESSAGES.en.guided.liveOutput;
const ZH = MESSAGES.zh.guided.liveOutput;

function callOf(id: number, role = 'critical_executor'): NonNullable<LiveOutputChunk['call']> {
  return { id, artifact_key: `M1-T1_exec_${id}`, role, model: 'gpt-6.2-sol@high', task_id: 'M1-T1', milestone_id: 'M1',
    started_at: 1797050000 };
}

/** A running call's answer; `offset` defaults to the end of what was sent so far. */
function chunk(text: string, offset: number, extra: Partial<LiveOutputChunk> = {}): LiveOutputChunk {
  return { call: callOf(412), running: true, available: true, offset, text, eof: true, reset: false, capped: false, ...extra };
}

const NO_CALL: LiveOutputChunk = {
  call: null, running: false, available: false, offset: 0, text: '', eof: true, reset: false, capped: false,
};

/** The file is gone: no text, the asked offset comes back. */
function gone(offset: number, extra: Partial<LiveOutputChunk> = {}): LiveOutputChunk {
  return chunk('', offset, { running: false, available: false, ...extra });
}

describe('applyLiveChunk', () => {
  test('appends each part and takes the next offset from the answer', () => {
    const first = applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('> npm test\n', 11));
    expect(first).toMatchObject({ text: '> npm test\n', offset: 11, phase: 'running', trimmed: false, capped: false });
    expect(first.call?.id).toBe(412);
    const second = applyLiveChunk(first, chunk('All green\n', 21));
    expect(second).toMatchObject({ text: '> npm test\nAll green\n', offset: 21, phase: 'running' });
    // A part without a line break (a streamed sentence) joins the same line.
    expect(applyLiveChunk(second, chunk('more', 25)).text).toBe('> npm test\nAll green\nmore');
  });

  test('a reset and a new call both drop what was shown', () => {
    const shown = applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('old text\n', 9));
    expect(applyLiveChunk(shown, chunk('from the start\n', 15, { reset: true })))
      .toMatchObject({ text: 'from the start\n', offset: 15 });
    const next = applyLiveChunk(shown, chunk('review begins\n', 14, { call: callOf(413, 'milestone_reviewer') }));
    expect(next).toMatchObject({ text: 'review begins\n', offset: 14, phase: 'running' });
    expect(next.call).toMatchObject({ id: 413, role: 'milestone_reviewer' });
  });

  test('names each state: no call, no live output, running without text, running, ended', () => {
    expect(applyLiveChunk(EMPTY_LIVE_OUTPUT, NO_CALL)).toEqual(EMPTY_LIVE_OUTPUT);
    expect(applyLiveChunk(EMPTY_LIVE_OUTPUT, NO_CALL).phase).toBe('none');
    expect(applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('', 0, { available: false })).phase).toBe('unavailable');
    expect(applyLiveChunk(EMPTY_LIVE_OUTPUT, gone(0)).phase).toBe('unavailable');
    expect(applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('', 0)).phase).toBe('waiting');
    expect(applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('a\n', 2)).phase).toBe('running');
    expect(applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('a\n', 2, { running: false })).phase).toBe('ended');
    // A call shown earlier that answers with nothing left goes back to no call.
    expect(applyLiveChunk(applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('a\n', 2)), NO_CALL)).toEqual(EMPTY_LIVE_OUTPUT);
  });

  test('keeps the shown text and marks the call ended once its file is gone', () => {
    const shown = applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('line 1\nline 2\n', 14, { capped: true }));
    const ended = applyLiveChunk(shown, gone(14));
    expect(ended).toMatchObject({ text: 'line 1\nline 2\n', offset: 14, phase: 'ended', capped: true });
    // Asking again changes nothing.
    expect(applyLiveChunk(ended, gone(14))).toEqual(ended);
  });

  test('a call followed while it printed nothing has ended once its file is gone, not "no live output"', () => {
    const waiting = applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('', 0));
    expect(waiting.phase).toBe('waiting');
    const ended = applyLiveChunk(waiting, gone(0));
    expect(ended).toMatchObject({ text: '', phase: 'ended' });
    expect(applyLiveChunk(ended, gone(0)).phase).toBe('ended');
    // A call that had no file when first read stays without live output, and so does another call.
    const unavailable = applyLiveChunk(EMPTY_LIVE_OUTPUT, gone(0));
    expect(applyLiveChunk(unavailable, gone(0)).phase).toBe('unavailable');
    expect(applyLiveChunk(waiting, gone(0, { call: callOf(413) })).phase).toBe('unavailable');
  });

  test('keeps only the last 400,000 characters and says that earlier output was dropped', () => {
    expect(LIVE_OUTPUT_MAX_CHARS).toBe(400_000);
    const first = applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('a'.repeat(399_990), 399_990));
    expect(first.trimmed).toBe(false);
    const second = applyLiveChunk(first, chunk('0123456789tail', 400_004));
    expect(second.text).toHaveLength(400_000);
    expect(second.text.startsWith('aaaa')).toBe(true);
    expect(second.text.endsWith('0123456789tail')).toBe(true);
    expect(second.trimmed).toBe(true);
    // The mark stays for this call and goes with the next one.
    expect(applyLiveChunk(second, chunk('x', 400_005)).trimmed).toBe(true);
    expect(applyLiveChunk(second, chunk('x', 1, { call: callOf(413) })).trimmed).toBe(false);
    // A cut never leaves half of a character pair at the start.
    const pair = applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk(`\u{1F600}${'b'.repeat(399_999)}`, 1));
    expect(pair.text).toBe('b'.repeat(399_999));
    expect(pair.trimmed).toBe(true);
  });

  test('reports a capped output while the file can be read', () => {
    const capped = applyLiveChunk(EMPTY_LIVE_OUTPUT, chunk('a\n', 2, { capped: true }));
    expect(capped.capped).toBe(true);
    expect(applyLiveChunk(capped, chunk('', 2, { capped: false })).capped).toBe(false);
    expect(applyLiveChunk(capped, gone(2, { call: callOf(413) })).capped).toBe(false);
  });
});

describe('createLiveOutputPoller', () => {
  afterEach(() => { vi.useRealTimers(); });

  /** A loader that answers from a queue; the last answer repeats. */
  function scripted(answers: (LiveOutputChunk | Error)[]) {
    const seen: LiveOutputView[] = [];
    const load = vi.fn(async (_offset: number, _raw: boolean) => {
      const next = answers.length > 1 ? answers.shift()! : answers[0];
      if (next instanceof Error) throw next;
      return next;
    });
    return { load, seen, onView: (view: LiveOutputView) => { seen.push(view); } };
  }

  test('reads at once, then every two seconds, each time from the offset of the last answer', async () => {
    vi.useFakeTimers();
    expect(LIVE_OUTPUT_POLL_MS).toBe(2000);
    const { load, seen, onView } = scripted([chunk('one\n', 4), chunk('two\n', 8), chunk('', 8)]);
    const poller = createLiveOutputPoller(load, onView);
    poller.start('target', false);
    expect(load).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(0);
    expect(seen.map((view) => view.text)).toEqual(['one\n']);
    await vi.advanceTimersByTimeAsync(1999);
    expect(load).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    await vi.advanceTimersByTimeAsync(2000);
    expect(load.mock.calls).toEqual([[0, false], [4, false], [8, false]]);
    expect(seen.map((view) => view.text)).toEqual(['one\n', 'one\ntwo\n', 'one\ntwo\n']);
    poller.stop();
  });

  test('never has two requests on their way, however slow an answer is', async () => {
    vi.useFakeTimers();
    let finish!: (value: LiveOutputChunk) => void;
    const load = vi.fn((_offset: number, _raw: boolean) => new Promise<LiveOutputChunk>((resolve) => { finish = resolve; }));
    const seen: string[] = [];
    const poller = createLiveOutputPoller(load, (view) => seen.push(view.text));
    poller.start('target', false);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(load).toHaveBeenCalledTimes(1);
    finish(chunk('slow\n', 5));
    await vi.advanceTimersByTimeAsync(1999);
    expect(load).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(load).toHaveBeenCalledTimes(2);
    expect(seen).toEqual(['slow\n']);
    poller.stop();
  });

  test.each([
    ['is over and read to its end', chunk('done\n', 5, { running: false, eof: true })],
    ['is over and has no file', gone(0, { eof: false })],
  ])('a call poller stops once the call %s', async (_case, last) => {
    vi.useFakeTimers();
    const { load, seen, onView } = scripted([chunk('work\n', 5), last]);
    createLiveOutputPoller(load, onView).start('call', false);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(2000);
    expect(load).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(load).toHaveBeenCalledTimes(2);
    expect(seen.at(-1)?.phase).toBe('ended');
    expect(seen.at(-1)?.text.startsWith('work\n')).toBe(true);
  });

  test('a call poller keeps reading a finished call until it reaches the end of the file', async () => {
    vi.useFakeTimers();
    const { load, seen, onView } = scripted([
      chunk('part 1\n', 7, { running: false, eof: false }), chunk('part 2\n', 14, { running: false, eof: true }),
    ]);
    createLiveOutputPoller(load, onView).start('call', false);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(load.mock.calls).toEqual([[0, false], [7, false]]);
    expect(seen.at(-1)).toMatchObject({ text: 'part 1\npart 2\n', phase: 'ended' });
  });

  test('output already written is read part after part without waiting, then every two seconds again', async () => {
    vi.useFakeTimers();
    const { load, seen, onView } = scripted([
      chunk('part 1\n', 7, { eof: false }), chunk('part 2\n', 14, { eof: false }), chunk('part 3\n', 21), chunk('', 21),
    ]);
    const poller = createLiveOutputPoller(load, onView);
    poller.start('target', false);
    await vi.advanceTimersByTimeAsync(0);
    expect(load.mock.calls).toEqual([[0, false], [7, false], [14, false]]);
    expect(seen.at(-1)?.text).toBe('part 1\npart 2\npart 3\n');
    await vi.advanceTimersByTimeAsync(1999);
    expect(load).toHaveBeenCalledTimes(3);
    await vi.advanceTimersByTimeAsync(1);
    expect(load.mock.calls.at(-1)).toEqual([21, false]);
    poller.stop();
  });

  test('an answer that is not at the end and brings nothing new waits for the next interval', async () => {
    vi.useFakeTimers();
    const { load, onView } = scripted([chunk('', 0, { eof: false })]);
    const poller = createLiveOutputPoller(load, onView);
    poller.start('target', false);
    await vi.advanceTimersByTimeAsync(1999);
    expect(load).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(load).toHaveBeenCalledTimes(2);
    poller.stop();
  });

  test('a target poller keeps reading after a call ends and picks up the next call from its beginning', async () => {
    vi.useFakeTimers();
    const review = callOf(413, 'milestone_reviewer');
    const { load, seen, onView } = scripted([
      chunk('executing\n', 10),
      // The call succeeded and its file was removed: the text stays, marked ended.
      gone(10),
      gone(10),
      // The review began. This answer was read at the old offset, so it is not shown.
      chunk('middle of the review\n', 31, { call: review }),
      chunk('review line 1\n', 14, { call: review }),
      chunk('review line 2\n', 28, { call: review }),
    ]);
    const poller = createLiveOutputPoller(load, onView);
    poller.start('target', false);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(2000);
    await vi.advanceTimersByTimeAsync(2000);
    expect(seen.map((view) => [view.phase, view.text])).toEqual([
      ['running', 'executing\n'], ['ended', 'executing\n'], ['ended', 'executing\n'],
    ]);
    // The next read finds the new call and asks again from 0 at once.
    await vi.advanceTimersByTimeAsync(2000);
    expect(load.mock.calls.map(([offset]) => offset)).toEqual([0, 10, 10, 10, 0]);
    expect(seen.at(-1)).toMatchObject({ phase: 'running', text: 'review line 1\n' });
    expect(seen.at(-1)?.call?.id).toBe(413);
    expect(seen.some((view) => view.text.includes('middle of the review'))).toBe(false);
    await vi.advanceTimersByTimeAsync(2000);
    expect(load.mock.calls.at(-1)).toEqual([14, false]);
    expect(seen.at(-1)?.text).toBe('review line 1\nreview line 2\n');
    poller.stop();
  });

  test('a new call found on the first read is shown as it came', async () => {
    vi.useFakeTimers();
    const { load, seen, onView } = scripted([gone(0), chunk('fresh\n', 6, { call: callOf(413) })]);
    const poller = createLiveOutputPoller(load, onView);
    poller.start('target', false);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(2000);
    expect(load.mock.calls.map(([offset]) => offset)).toEqual([0, 0]);
    expect(seen.map((view) => [view.phase, view.text])).toEqual([['unavailable', ''], ['running', 'fresh\n']]);
    poller.stop();
  });

  test('stop ends the reading and drops an answer that arrives later', async () => {
    vi.useFakeTimers();
    let finish!: (value: LiveOutputChunk) => void;
    const load = vi.fn((_offset: number, _raw: boolean) => new Promise<LiveOutputChunk>((resolve) => { finish = resolve; }));
    const onView = vi.fn();
    const poller = createLiveOutputPoller(load, onView);
    poller.start('target', false);
    poller.stop();
    finish(chunk('too late\n', 9));
    await vi.advanceTimersByTimeAsync(60_000);
    expect(onView).not.toHaveBeenCalled();
    expect(load).toHaveBeenCalledTimes(1);

    // Stopped between two reads: the waiting read never goes out.
    const { load: steady, seen, onView: show } = scripted([chunk('a\n', 2)]);
    const second = createLiveOutputPoller(steady, show);
    second.start('target', false);
    await vi.advanceTimersByTimeAsync(0);
    second.stop();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(steady).toHaveBeenCalledTimes(1);
    expect(seen).toHaveLength(1);
  });

  test('starting again reads from 0 in the asked form, after the request on its way has come back', async () => {
    vi.useFakeTimers();
    const waiting: ((value: LiveOutputChunk) => void)[] = [];
    const load = vi.fn((_offset: number, _raw: boolean) => new Promise<LiveOutputChunk>((resolve) => { waiting.push(resolve); }));
    const seen: string[] = [];
    const poller = createLiveOutputPoller(load, (view) => seen.push(view.text));
    poller.start('target', false);
    waiting.shift()!(chunk('readable\n', 9));
    await vi.advanceTimersByTimeAsync(2000);
    expect(load.mock.calls).toEqual([[0, false], [9, false]]);

    // The raw form is asked for while the second read is still on its way.
    poller.start('target', true);
    expect(load).toHaveBeenCalledTimes(2);
    waiting.shift()!(chunk('readable, late\n', 24));
    await vi.advanceTimersByTimeAsync(0);
    expect(load.mock.calls.at(-1)).toEqual([0, true]);
    expect(load).toHaveBeenCalledTimes(3);
    expect(seen).toEqual(['readable\n']);
    waiting.shift()!(chunk('{"type":"item.completed"}\n', 26));
    await vi.advanceTimersByTimeAsync(0);
    expect(seen).toEqual(['readable\n', '{"type":"item.completed"}\n']);
    await vi.advanceTimersByTimeAsync(2000);
    expect(load.mock.calls.at(-1)).toEqual([26, true]);
    poller.stop();
  });

  test('a failed read changes nothing and is tried again', async () => {
    vi.useFakeTimers();
    const { load, seen, onView } = scripted([chunk('kept\n', 5), new Error('down'), chunk('more\n', 10)]);
    const poller = createLiveOutputPoller(load, onView);
    poller.start('call', false);
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(2000);
    expect(seen.map((view) => view.text)).toEqual(['kept\n']);
    await vi.advanceTimersByTimeAsync(2000);
    expect(load.mock.calls).toEqual([[0, false], [5, false], [5, false]]);
    expect(seen.map((view) => view.text)).toEqual(['kept\n', 'kept\nmore\n']);
    poller.stop();
  });
});

describe('LiveCallOutputView', () => {
  const noop = () => undefined;
  const viewOf = (answers: LiveOutputChunk[]) => answers.reduce(applyLiveChunk, EMPTY_LIVE_OUTPUT);
  const html = (view: LiveOutputView, locale: 'en' | 'zh' = 'en', extra: { mode?: 'target' | 'call'; raw?: boolean; compactHeader?: boolean } = {}) =>
    renderToStaticMarkup(createElement(LiveCallOutputView, {
      view, locale, mode: extra.mode ?? 'target', raw: extra.raw ?? false, compactHeader: extra.compactHeader ?? false, onRawChange: noop,
    }));
  const stateOf = (markup: string) => /class="live-call-output__state(?:-pill)?" role="status">([^<]*)<\/(?:p|span)>/.exec(markup)?.[1];

  test.each([
    ['none', [NO_CALL], EN.noCall, ZH.noCall],
    ['unavailable', [chunk('', 0, { available: false })], EN.unavailable, ZH.unavailable],
    ['waiting', [chunk('', 0)], EN.waiting, ZH.waiting],
    ['ended', [chunk('done\n', 5), gone(5)], EN.ended, ZH.ended],
  ] as const)('says one sentence for the %s state in both languages', (phase, answers, en, zh) => {
    const view = viewOf([...answers]);
    expect(view.phase).toBe(phase);
    expect(stateOf(html(view, 'en'))).toBe(en);
    expect(stateOf(html(view, 'zh'))).toBe(zh);
    expect(html(view)).toContain(`data-phase="${phase}"`);
  });

  test('acknowledges provider events before the first visible tool or answer', () => {
    const view = viewOf([chunk('', 64)]);
    expect(stateOf(html(view, 'zh'))).toBe('已收到模型事件，正在等待正文或工具调用。');
    expect(stateOf(html(view, 'en'))).toBe('Receiving events. Waiting for text or a tool call.');
    expect(stateOf(html(view, 'zh', { compactHeader: true }))).toBe(ZH.receiving);
  });

  test('the sentences are the agreed plain ones', () => {
    expect(EN).toMatchObject({
      noCall: 'No model call has started here yet.',
      unavailable: 'This call has no live output.',
      waiting: 'The call is running but has printed nothing yet. Some tools only print when they finish.',
      ended: 'This call has ended.',
      capped: 'The output is too long. The rest was not recorded.',
      earlierOmitted: 'Earlier output is not shown.',
    });
    expect(ZH).toMatchObject({
      noCall: '暂无模型调用。',
      unavailable: '本次调用无实时输出。',
      waiting: '运行中，暂无输出（部分工具仅在结束时输出）',
      ended: '本次调用已结束。',
      capped: '输出过长，后续内容已截断',
      earlierOmitted: '较早的输出已省略。',
    });
  });

  test('a running call shows its text and who runs it, with no state sentence', () => {
    const markup = html(viewOf([chunk('> npm test\nAll green\n', 21)]));
    expect(stateOf(markup)).toBeUndefined();
    expect(markup).toContain('L2 Critical Executor');
    expect(markup).toContain('<code>gpt-6.2-sol@high</code>');
    expect(markup).toContain('&gt; npm test\nAll green\n</pre>');
    expect(markup).not.toContain('live-output-trimmed');
    expect(markup).not.toContain('live-output-capped');
    // Following the newest output is the default, so there is nothing to go back to.
    expect(markup).not.toContain(EN.backToLatest);
  });

  test('the text is a named, focusable, scrollable region in a monospace face', () => {
    const markup = html(viewOf([chunk('line\n', 5)]), 'zh');
    const region = /<pre[^>]*data-field="live-output-text"[^>]*>/.exec(markup)?.[0] ?? '';
    expect(region).toContain('class="live-call-output__text"');
    expect(region).toContain('role="region"');
    expect(region).toContain(`aria-label="${ZH.regionAria}"`);
    expect(region).toContain('tabindex="0"');

    const css = readFileSync(new URL('./LiveCallOutput.css', import.meta.url), 'utf8');
    const rule = /\.live-call-output__text\s*\{([^}]*)\}/.exec(css)?.[1] ?? '';
    expect(rule).toMatch(/font-family:\s*var\(--font-mono\)/);
    expect(rule).toMatch(/overflow:\s*auto/);
    expect(rule).toMatch(/max-height:/);
    expect(css).not.toMatch(/animation|transition/);
  });

  test('shows the output as written: no Markdown, no HTML', () => {
    const markup = html(viewOf([chunk('**bold** and `code`\n# heading\n<img src=x onerror=alert(1)>\n', 60)]));
    expect(markup).toContain('**bold** and `code`\n# heading\n&lt;img src=x onerror=alert(1)&gt;\n');
    expect(markup).not.toMatch(/<strong>|<h1|<img|markdown-view/);
  });

  test('says when earlier output was dropped, above the text, and when the recording stopped, below it', () => {
    const view = { ...viewOf([chunk('tail\n', 5, { capped: true })]), trimmed: true };
    const markup = html(view);
    expect(markup).toContain(EN.earlierOmitted);
    expect(markup).toContain(EN.capped);
    expect(markup.indexOf(EN.earlierOmitted)).toBeLessThan(markup.indexOf('<pre'));
    expect(markup.indexOf('</pre>')).toBeLessThan(markup.indexOf(EN.capped));
    expect(html(view, 'zh')).toContain(ZH.earlierOmitted);
    expect(html(view, 'zh')).toContain(ZH.capped);
  });

  test('the raw switch is a labelled checkbox that shows its state', () => {
    const off = html(viewOf([chunk('a\n', 2)]));
    const label = /<label class="live-call-output__raw">([\s\S]*?)<\/label>/.exec(off)?.[1] ?? '';
    expect(label).toContain('<input type="checkbox"');
    expect(label).not.toContain('checked');
    expect(label).toContain(`<span>${EN.raw}</span>`);
    const on = html(viewOf([chunk('a\n', 2)]), 'zh', { raw: true });
    expect(/<label class="live-call-output__raw">([\s\S]*?)<\/label>/.exec(on)?.[1]).toMatch(/checked=""[\s\S]*原始输出/);
  });

  test('the heading sits one level lower in the dock than in a drawer', () => {
    const view = viewOf([chunk('a\n', 2)]);
    expect(html(view, 'en', { mode: 'target' })).toContain(`<h3>${EN.title}</h3>`);
    expect(html(view, 'en', { mode: 'call' })).toContain(`<h4>${EN.title}</h4>`);
    expect(html(view, 'en', { mode: 'call' })).toContain('data-mode="call"');
  });

  test('compactHeader drops the generic title while keeping role, model, state and raw toggle on one row', () => {
    const view = viewOf([chunk('a\n', 2), gone(2)]);
    const markup = html(view, 'en', { mode: 'call', compactHeader: true });
    expect(markup).not.toContain(`<h4>${EN.title}</h4>`);
    expect(markup).toContain('live-call-output__head--compact');
    expect(markup).toContain('L2 Critical Executor');
    expect(markup).toContain('gpt-6.2-sol@high');
    expect(markup).toContain(EN.ended);
    expect(markup).toContain(EN.raw);
  });
});

describe('LiveCallOutput', () => {
  let root: Root | undefined;
  afterEach(() => {
    act(() => root?.unmount());
    root = undefined;
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  type Scrollable = TestElement & { scrollTop: number; scrollHeight: number; clientHeight: number };

  async function mount(initial: LiveCallOutputProps) {
    vi.useFakeTimers();
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', document.defaultView);
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    const container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container as unknown as HTMLElement);
    let props = initial;
    await act(async () => { root!.render(createElement(LiveCallOutput, props)); });
    const all = (predicate: (el: TestElement) => boolean) => collectElements(container, predicate);
    return {
      container,
      async rerender(next: Partial<LiveCallOutputProps>) {
        props = { ...props, ...next };
        await act(async () => { root!.render(createElement(LiveCallOutput, props)); });
      },
      async tick(ms: number) { await act(async () => { await vi.advanceTimersByTimeAsync(ms); }); },
      section: () => all((el) => el.getAttribute('data-field') === 'live-output')[0],
      output: () => all((el) => el.tagName === 'PRE')[0] as Scrollable | undefined,
      state: () => all((el) => el.getAttribute('role') === 'status')[0]?.textContent,
      rawSwitch: () => all((el) => el.tagName === 'INPUT')[0],
      latestButton: () => all((el) => el.tagName === 'BUTTON')[0],
    };
  }

  /** A loader whose answers the test hands out one by one. */
  function manual() {
    const waiting: { resolve(value: LiveOutputChunk): void; reject(reason: Error): void }[] = [];
    const load = vi.fn((_offset: number, _raw: boolean) =>
      new Promise<LiveOutputChunk>((resolve, reject) => { waiting.push({ resolve, reject }); }));
    return {
      load,
      async answer(value: LiveOutputChunk | Error) {
        const next = waiting.shift();
        assert(next, 'Expected a request on its way');
        await act(async () => { if (value instanceof Error) next.reject(value); else next.resolve(value); });
      },
      onTheirWay: () => waiting.length,
    };
  }

  test('shows nothing until the first answer, then follows the call every two seconds', async () => {
    const source = manual();
    const view = await mount({ load: source.load, mode: 'target', enabled: true, locale: 'en' });
    expect(source.load.mock.calls).toEqual([[0, false]]);
    expect(view.container.childNodes).toHaveLength(0);

    await source.answer(chunk('first\n', 6));
    expect(view.section()?.getAttribute('data-phase')).toBe('running');
    expect(view.output()?.textContent).toBe('first\n');
    await view.tick(1999);
    expect(source.load).toHaveBeenCalledTimes(1);
    await view.tick(1);
    expect(source.load.mock.calls.at(-1)).toEqual([6, false]);
    await source.answer(chunk('second\n', 13));
    expect(view.output()?.textContent).toBe('first\nsecond\n');
  });

  test('a loader that keeps failing leaves nothing on the page', async () => {
    const source = manual();
    const view = await mount({ load: source.load, mode: 'target', enabled: true, locale: 'en' });
    await source.answer(new Error('404'));
    await view.tick(2000);
    await source.answer(new Error('404'));
    expect(source.load).toHaveBeenCalledTimes(2);
    expect(view.container.childNodes).toHaveLength(0);
  });

  test('does not read while disabled; disabling stops the reading and hides a late answer', async () => {
    const source = manual();
    const view = await mount({ load: source.load, mode: 'target', enabled: false, locale: 'en' });
    await view.tick(10_000);
    expect(source.load).not.toHaveBeenCalled();

    await view.rerender({ enabled: true });
    await source.answer(chunk('shown\n', 6));
    await view.tick(2000);
    expect(source.load).toHaveBeenCalledTimes(2);
    await view.rerender({ enabled: false });
    await source.answer(chunk('late\n', 11));
    await view.tick(60_000);
    expect(source.load).toHaveBeenCalledTimes(2);
    expect(view.output()?.textContent).toBe('shown\n');

    // Enabled again, it reads the call from its beginning.
    await view.rerender({ enabled: true });
    expect(source.load.mock.calls.at(-1)).toEqual([0, false]);
    await source.answer(chunk('shown\nlate\n', 11));
    expect(view.output()?.textContent).toBe('shown\nlate\n');
  });

  test('unmounting stops the reading', async () => {
    const source = manual();
    const view = await mount({ load: source.load, mode: 'target', enabled: true, locale: 'en' });
    await source.answer(chunk('a\n', 2));
    act(() => root!.unmount());
    root = undefined;
    await view.tick(60_000);
    expect(source.load).toHaveBeenCalledTimes(1);
  });

  test('a new loader function on every render does not restart the reading', async () => {
    const source = manual();
    const view = await mount({ load: (offset, raw) => source.load(offset, raw), mode: 'target', enabled: true, locale: 'en' });
    await source.answer(chunk('a\n', 2));
    await view.rerender({ load: (offset, raw) => source.load(offset, raw) });
    await view.rerender({ load: (offset, raw) => source.load(offset, raw), locale: 'zh' });
    expect(source.load).toHaveBeenCalledTimes(1);
    await view.tick(2000);
    expect(source.load.mock.calls.at(-1)).toEqual([2, false]);
  });

  test('keeps the text and says the call has ended once its file is gone; a call view then stops', async () => {
    const source = manual();
    const view = await mount({ load: source.load, mode: 'call', enabled: true, locale: 'zh' });
    await source.answer(chunk('最后一行\n', 13));
    await view.tick(2000);
    await source.answer(gone(13));
    expect(view.output()?.textContent).toBe('最后一行\n');
    expect(view.state()).toBe(ZH.ended);
    expect(view.section()?.getAttribute('data-phase')).toBe('ended');
    await view.tick(60_000);
    expect(source.load).toHaveBeenCalledTimes(2);
  });

  test('the raw switch clears the text and reads again from 0 with raw, and back', async () => {
    const source = manual();
    const view = await mount({ load: source.load, mode: 'target', enabled: true, locale: 'en' });
    await source.answer(chunk('> npm test\n', 40));
    const toggle = async (checked: boolean) => {
      const input = view.rawSwitch();
      assert(input, 'Expected the raw switch');
      expect(resolveControlLabelText(input, view.container)).toBe(EN.raw);
      await act(async () => {
        (propsOf(input).onChange as (event: { currentTarget: { checked: boolean } }) => void)({ currentTarget: { checked } });
      });
    };

    await toggle(true);
    expect(view.output()).toBeUndefined();
    expect(view.section()).toBeDefined();
    expect(propsOf(view.rawSwitch()!).checked).toBe(true);
    expect(source.load.mock.calls.at(-1)).toEqual([0, true]);
    await source.answer(chunk('{"type":"item.started"}\n', 24));
    expect(view.output()?.textContent).toBe('{"type":"item.started"}\n');
    await view.tick(2000);
    expect(source.load.mock.calls.at(-1)).toEqual([24, true]);
    await source.answer(chunk('', 24));

    await toggle(false);
    expect(source.load.mock.calls.at(-1)).toEqual([0, false]);
    await source.answer(chunk('> npm test\n', 40));
    expect(view.output()?.textContent).toBe('> npm test\n');
    expect(propsOf(view.rawSwitch()!).checked).toBe(false);
  });

  test('follows the bottom until the user scrolls up, and "Back to latest" follows again', async () => {
    const source = manual();
    const view = await mount({ load: source.load, mode: 'target', enabled: true, locale: 'en' });
    const scrollTo = async (el: Scrollable, scrollTop: number) => {
      el.scrollTop = scrollTop;
      await act(async () => { (propsOf(el).onScroll as (event: { currentTarget: Scrollable }) => void)({ currentTarget: el }); });
    };
    const more = async (text: string, offset: number, scrollHeight: number) => {
      // The region grows before the answer is drawn.
      Object.assign(view.output() ?? {}, { scrollHeight });
      await source.answer(chunk(text, offset));
      await view.tick(2000);
    };

    await source.answer(chunk('line 1\n', 7));
    const el = Object.assign(view.output()!, { scrollHeight: 1000, clientHeight: 200, scrollTop: 0 });
    await view.tick(2000);
    await more('line 2\n', 14, 1100);
    expect(el.scrollTop).toBe(1100);
    expect(view.latestButton()).toBeUndefined();

    // Scrolled up to read: new output leaves the position alone and the button appears.
    await scrollTo(el, 300);
    const button = view.latestButton();
    assert(button, 'Expected the back-to-latest button');
    expect(button.textContent).toBe(EN.backToLatest);
    expect(button.getAttribute('type')).toBe('button');
    await more('line 3\n', 21, 1200);
    expect(el.scrollTop).toBe(300);
    expect(view.output()).toBe(el);

    // The button goes to the newest line and following resumes.
    await act(async () => { (propsOf(view.latestButton()!).onClick as () => void)(); });
    expect(el.scrollTop).toBe(1200);
    expect(view.latestButton()).toBeUndefined();
    await more('line 4\n', 28, 1300);
    expect(el.scrollTop).toBe(1300);

    // Scrolling back to within a few lines of the bottom also follows again.
    await scrollTo(el, 500);
    expect(view.latestButton()).toBeDefined();
    await scrollTo(el, 1300 - 200 - 30);
    expect(view.latestButton()).toBeUndefined();

    // Starting a new call on the same target resumes auto-follow even if the user scrolled up on the old call.
    await scrollTo(el, 400);
    expect(view.latestButton()).toBeDefined();
    await source.answer(chunk('review begins\n', 14, { call: callOf(413, 'milestone_reviewer') }));
    // The poller discards the answer read at the old offset and re-reads the new call from 0.
    expect(source.load.mock.calls.at(-1)).toEqual([0, false]);
    await source.answer(chunk('review begins\n', 14, { call: callOf(413, 'milestone_reviewer') }));
    expect(view.latestButton()).toBeUndefined();
    expect(el.scrollTop).toBe(1300);
  });
});
