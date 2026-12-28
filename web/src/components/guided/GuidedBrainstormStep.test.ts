import { act, createElement } from 'react';
import { flushSync } from 'react-dom';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, type BlueprintCard, type BrainstormTurnResult, type ChecklistItem, type GuidedSession,
  BatonApiClient, type LaunchNotReadyEntry, type ProposeBindingsResponse, type RecommendedLineup,
  RepairPlanChangedError, type RepairPreviewRequest, type RepairSnapshot, type RoleFallbackWarning } from '../../api/client';
import { formatProviderDisplay } from '../../i18n/presets';
import { MESSAGES } from '../../i18n/messages';
import {
  clickNode, findButton, collectElements, deferred, memoryStorage, mount as mountDom, propsOf as reactProps, unmountAll, type TestNode,
} from '../../testSupport/reactDom';
import { dispatchBlueprintCarryIn } from '../../lib/blueprintCarryIn';
import type { BudgetProfile, RfcReadinessResult } from '../../types/graph';
import * as rfcStepModule from '../inspector/wizard/RfcStep';
import * as launchBarModule from './GuidedLaunchBar';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import { REPAIR_COPY, type RepairPreviewFetch } from './repairPreview';
import {
  appendTurn,
  applyExample,
  BRAINSTORM_SCENARIOS,
  BrainstormTurn,
  brainstormRequestContext,
  brainstormStorageKey,
  canLaunch,
  checklistProgress,
  clearBrainstorm,
  createLaunchFlight,
  editPrefill,
  FEATURED_SCENARIO_IDS,
  launchRequest,
  GuidedBrainstormStep,
  loadBrainstorm,
  loadTypewriterPref,
  normalizeChecklist,
  notReadyReason,
  retryBrainstormTurn,
  retryTranscript,
  selectBrainstormResult,
  saveBrainstorm,
  saveTypewriterPref,
  sendBrainstormTurn,
  startKeyedLaunch,
  shouldSubmitOnKey,
  typewriterFrames,
  TYPEWRITER_MAX_MS,
  TYPEWRITER_MIN_MS,
  waitingPhase,
  type GuidedBrainstormApi,
  type GuidedBrainstormStepProps,
} from './GuidedBrainstormStep';

const LINEUP: RecommendedLineup = {
  ready: true, roles: { planner: 'claude_sub' }, source: 'cli', notes_en: 'OK', notes_zh: 'OK zh',
};

function card(score: number, ready: boolean): BlueprintCard {
  return {
    title: 'Todo app', summary: 'A small todo app.', deliverables: ['web/index.html'], touched_areas: ['web/'],
    verification_plan: ['npm test'], readiness_score: score, ready_to_launch: ready,
  };
}

function checklist(statuses: Record<string, ChecklistItem['status']> = {}): ChecklistItem[] {
  return (['what', 'who', 'scope', 'limits', 'done'] as const).map((id) => {
    const status = statuses[id] ?? 'open';
    return { id, status, value: status === 'open' ? '' : `${id} value` };
  });
}

function turnResult(reply: string, ready: boolean, extra: Partial<BrainstormTurnResult> = {}): BrainstormTurnResult {
  return {
    reply,
    rfc_markdown: `# Todo\n\n${reply}`,
    blueprint: card(ready ? 92 : 40, ready),
    provider_used: null,
    offline: true,
    guide: { question: 'Who is it for?', options: ['Me', 'My team'], checklist: checklist({ what: 'clear' }) },
    error: null,
    ...extra,
  };
}

function fakeApi(replies: BrainstormTurnResult[], calls: string[] = []) {
  const queue = [...replies];
  return {
    calls, brainstormChat: vi.fn(async () => {
      calls.push('chat');
      return queue.shift()!;
    }), startRun: vi.fn(async (): Promise<{ run_id: string; warnings?: RoleFallbackWarning[] }> => {
      calls.push('start');
      return { run_id: 'run-42' };
    }),
  } satisfies GuidedBrainstormApi & { calls: string[] };
}

const brokenStorage = {
  getItem: () => { throw new Error('blocked'); }, setItem: () => { throw new Error('full'); },
  removeItem: () => { throw new Error('blocked'); },
};

describe('pure helpers', () => {
  test('appendTurn returns a new array and leaves the input untouched', () => {
    const before = [{ role: 'user' as const, content: 'hi' }];
    const after = appendTurn(before, 'assistant', 'hello');
    expect(after).toEqual([{ role: 'user', content: 'hi' }, { role: 'assistant', content: 'hello' }]);
    expect(before).toHaveLength(1);
  });

  test('canLaunch requires ready_to_launch', () => {
    expect(canLaunch(null)).toBe(false);
    expect(canLaunch(card(95, false))).toBe(false);
    expect(canLaunch(card(95, true))).toBe(true);
  });

  test('examples fill an empty box or replace another example, never the user\'s own words', () => {
    const [first, second] = BRAINSTORM_SCENARIOS;
    expect(applyExample('', first.prompt_zh)).toBe(first.prompt_zh);
    expect(applyExample('  ', first.prompt_en)).toBe(first.prompt_en);
    expect(applyExample(first.prompt_en, second.prompt_en)).toBe(second.prompt_en);
    expect(applyExample('My own idea', second.prompt_en)).toBe('My own idea');
  });

  test('change prefill replaces an earlier change prefix and keeps the rest', () => {
    const prefixes = ['About "A", I want to change it to: ', 'About "B", I want to change it to: '];
    expect(editPrefill('', prefixes[0], prefixes)).toBe(prefixes[0]);
    expect(editPrefill(`${prefixes[0]}only admins`, prefixes[1], prefixes)).toBe(`${prefixes[1]}only admins`);
    expect(editPrefill('draft text', prefixes[1], prefixes)).toBe(`${prefixes[1]}draft text`);
    for (const body of ['\n    indented', prefixes[0].trimEnd(), 'First: ' + prefixes[0]]) {
      expect(editPrefill(body, prefixes[1], prefixes)).toBe(prefixes[1] + body);
      expect(editPrefill(prefixes[0] + body, prefixes[1], prefixes)).toBe(prefixes[1] + body);
    }
    expect(editPrefill(prefixes[0] + prefixes[1], prefixes[1], prefixes)).toBe(prefixes[1] + prefixes[1]);
  });

  test('Enter sends, Shift+Enter and IME composition do not', () => {
    expect(shouldSubmitOnKey({ key: 'Enter', shiftKey: false })).toBe(true);
    expect(shouldSubmitOnKey({ key: 'Enter', shiftKey: false, isComposing: false, keyCode: 13 })).toBe(true);
    expect(shouldSubmitOnKey({ key: 'Enter', shiftKey: true })).toBe(false);
    expect(shouldSubmitOnKey({ key: 'Enter', shiftKey: false, isComposing: true })).toBe(false);
    expect(shouldSubmitOnKey({ key: 'Enter', shiftKey: false, isComposing: false, keyCode: 229 })).toBe(false);
    expect(shouldSubmitOnKey({ key: 'a', shiftKey: false })).toBe(false);
  });

  test('checklist is normalized to five ordered items and counted', () => {
    const items = normalizeChecklist(turnResult('x', false, {
      guide: { question: '', options: [], checklist: [{ id: 'done', status: 'assumed', value: 'Run tests' }] },
    }));
    expect(items.map((item) => item.id)).toEqual(['what', 'who', 'scope', 'limits', 'done']);
    expect(items[4]).toEqual({ id: 'done', status: 'assumed', value: 'Run tests' });
    expect(normalizeChecklist(null).every((item) => item.status === 'open')).toBe(true);
    expect(checklistProgress(checklist({ what: 'clear', who: 'clear', scope: 'assumed' }))).toEqual({
      clear: 2, assumed: 1, total: 5,
    });
  });

  test('not-ready reason names what is missing in plain words', () => {
    const labels = MESSAGES.en.guided.brainstorm;
    expect(notReadyReason(null, true, labels, ', ')).toBeNull();
    expect(notReadyReason(turnResult('x', true), true, labels, ', ')).toBeNull();
    expect(notReadyReason(turnResult('x', true), false, labels, ', ')).toBe(labels.notReadyLineup);
    expect(notReadyReason(turnResult('x', false), true, labels, ', ')).toBe(
      labels.notReadyMissing('Who it is for, How far this round goes, What must not change, How we know it is done'),
    );
    const allSettled = turnResult('x', false, {
      guide: { question: '', options: [], checklist: checklist({ what: 'clear', who: 'clear', scope: 'clear', limits: 'clear', done: 'assumed' }) },
    });
    expect(notReadyReason(allSettled, true, labels, ', ')).toBe(labels.notReadyCheck);
  });

  test('waiting copy moves from reading to drafting to slower than usual', () => {
    expect(waitingPhase(0)).toBe('understanding');
    expect(waitingPhase(4999)).toBe('understanding');
    expect(waitingPhase(5000)).toBe('drafting');
    expect(waitingPhase(44999)).toBe('drafting');
    expect(waitingPhase(45000)).toBe('slow');
  });

  test('typewriter frames grow to the full text and play in 2-4 seconds', () => {
    for (const text of ['Short reply here.', '这是一段比较短的中文回复。', 'word '.repeat(400), '长'.repeat(1000)]) {
      const { frames, intervalMs } = typewriterFrames(text);
      expect(frames[frames.length - 1]).toBe(text);
      expect(frames.length).toBeLessThanOrEqual(60);
      for (let i = 1; i < frames.length; i += 1) {
        expect(frames[i].startsWith(frames[i - 1])).toBe(true);
        expect(frames[i].length).toBeGreaterThan(frames[i - 1].length);
      }
      const total = intervalMs * frames.length;
      expect(total).toBeGreaterThanOrEqual(TYPEWRITER_MIN_MS - 60);
      expect(total).toBeLessThanOrEqual(TYPEWRITER_MAX_MS + 60);
    }
    expect(typewriterFrames('Hi')).toEqual({ frames: ['Hi'], intervalMs: 0 });
    expect(typewriterFrames('a  b\n\n中文 \u{1F469}\u200D\u{1F4BB}e\u0301!').frames).toEqual([
      'a  ', 'a  b\n\n', 'a  b\n\n中', 'a  b\n\n中文', 'a  b\n\n中文 ', 'a  b\n\n中文 \u{1F469}\u200D\u{1F4BB}e\u0301!',
    ]);
    expect(typewriterFrames('word '.repeat(400)).frames.map((frame) => frame.length / 5))
      .toEqual(Array.from({ length: 60 }, (_, index) => Math.round(((index + 1) * 400) / 60)));
  });
});

describe('protected online blueprint and keyed launch', () => {
  test('a retryable response keeps the prior blueprint and exposes a retry', () => {
    const previous = turnResult('Original blueprint', true, { offline: false, responding_model: 'first-model' });
    const failure = turnResult('Online request failed', false, {
      error: 'timeout', retryable: true, offline: false, responding_model: null,
    });
    const selected = selectBrainstormResult(previous, failure);
    expect(selected.turn).toBe(previous);
    expect(selected.retryError).toBe('timeout');
    expect(selectBrainstormResult(null, failure).turn).toBe(failure);
    const offline = turnResult('Offline template', false, { error: 'unavailable', offline: true });
    expect(selectBrainstormResult(null, offline).turn).toBe(offline);
  });

  test('two rapid launch attempts share a single in-flight operation', async () => {
    const flight = createLaunchFlight();
    const pending = deferred<string>();
    const launch = vi.fn(() => pending.promise);
    const first = flight(launch);
    const second = flight(launch);
    expect(launch).toHaveBeenCalledTimes(1);
    pending.resolve('run-id');
    await expect(first).resolves.toBe('run-id');
    await expect(second).resolves.toBe('run-id');
  });

  test('persists one request ID and exact payload before two rapid clicks dispatch one start call', async () => {
    const session = stoppedSession('# draft', {});
    session.workflow.launch_request_id = 'old-key';
    const calls: string[] = [];
    const pending = deferred<{ run_id: string }>();
    const startRun = vi.fn((_payload: Parameters<GuidedBrainstormApi['startRun']>[0]) => {
      calls.push('start'); return pending.promise;
    });
    const persistence = {
      save: vi.fn(() => { calls.push('save'); }), flush: vi.fn(async () => { calls.push('flush'); return session; }),
      ensureLaunchRequestId: vi.fn(async () => { calls.push('key'); return 'new-stable-key'; }),
    };
    const onPrepared = vi.fn();
    const options = { api: { startRun }, session, persistence, pending: null, onPrepared,
      request: { rfc_markdown: '# revised', lineup: { roles: LINEUP.roles, model_overrides: {} }, mode: 'overnight' as const, preset: null } };
    const flight = createLaunchFlight();
    const first = flight(() => startKeyedLaunch(options));
    const second = flight(() => startKeyedLaunch(options));
    await vi.waitFor(() => expect(startRun).toHaveBeenCalledOnce());
    expect(persistence.ensureLaunchRequestId).toHaveBeenCalledOnce();
    expect(persistence.save).toHaveBeenCalledWith({ workflow: { launch_request_id: null, guided_launch_parent: 'run-1' } });
    expect(calls.indexOf('flush')).toBeLessThan(calls.indexOf('start'));
    expect(startRun).toHaveBeenCalledWith(expect.objectContaining({ launch_request_id: 'new-stable-key', rfc_markdown: '# revised' }));
    expect(onPrepared).toHaveBeenCalledWith(startRun.mock.calls[0][0]);
    pending.resolve({ run_id: 'new-run' });
    await expect(first).resolves.toBe('new-run');
    await expect(second).resolves.toBe('new-run');
  });

  test('switches requested models without changing the prior transcript and reports the actual model', async () => {
    const api = fakeApi([turnResult('First response', true, { offline: false, responding_model: 'actual-first' }),
      turnResult('Second response', true, { offline: false, responding_model: 'actual-second' })]);
    const first = await sendBrainstormTurn(api, [], 'Idea', null, 'en', undefined, { requested_l0_model: 'one:first@high' });
    const second = await sendBrainstormTurn(api, first.messages, 'Change it', null, 'en', undefined, { requested_l0_model: 'two:second@high' });
    expect(second.messages.slice(0, 2)).toEqual(first.messages);
    expect(api.brainstormChat).toHaveBeenLastCalledWith(expect.objectContaining({ requested_l0_model: 'two:second@high' }));
    expect(renderToStaticMarkup(createElement(BrainstormTurn, { message: second.messages[3],
      modelLabel: 'Responded with', respondingModel: second.turn.responding_model }))).toContain('actual-second');
  });

  test('revision requests carry the previous draft, failure details, lineup and automatic model', () => {
    const session = stoppedSession('# prior', { run_summary: 'Build failed', current_sha: 'abc',
      failed_tasks: [{ id: 'T1', title: 'Tests' }, { id: 'T2', title: '' }], last_errors: { T1: 'pytest failed' } });
    session.workflow.lineup = { roles: LINEUP.roles, model_overrides: {}, size: 'medium' };
    expect(brainstormRequestContext(session, '# prior', 'Fix the tests', null, 'codex:strong@high')).toEqual({
      requested_l0_model: 'codex:strong@high',
      revision_context: { prior_rfc: '# prior', requested_changes: 'Fix the tests' },
      failure_context: 'Build failed\nT1 — Tests\nT2 — \nT1: pytest failed', previous_lineup: session.workflow.lineup,
    });
    expect(brainstormRequestContext(null, '', 'Idea', 'chosen:model', 'auto:model')).toEqual({ requested_l0_model: 'chosen:model' });
  });

  test('replays the persisted payload unchanged after an uncertain start', async () => {
    const pending = { launch_request_id: 'same-key', rfc_markdown: '# original', mode: 'panel' as const,
      lineup: { roles: { planner: 'codex_sub' }, model_overrides: {}, size: 'large' as const }, preset: 'specialist_panel' };
    const session = { active_run_id: 'parent' } as GuidedSession;
    const api = { startRun: vi.fn().mockResolvedValue({ run_id: 'recovered-run' }) };
    const persistence = { save: vi.fn(), flush: vi.fn(), ensureLaunchRequestId: vi.fn() };
    const result = await startKeyedLaunch({ api, session, persistence, pending, onPrepared: vi.fn(),
      request: { rfc_markdown: '# changed', lineup: { roles: {}, model_overrides: {} }, mode: 'overnight', preset: null } });
    expect(result).toBe('recovered-run');
    expect(api.startRun).toHaveBeenCalledWith(pending);
    expect(persistence.ensureLaunchRequestId).not.toHaveBeenCalled();
  });
});

describe('local persistence', () => {
  const saved = {
    messages: [{ role: 'user' as const, content: 'Build a todo app' }, { role: 'assistant' as const, content: 'Who is it for?' }],
    scenario: 'web_app', turn: turnResult('Who is it for?', false),
  };

  test('round-trips per project and clears', () => {
    const storage = memoryStorage();
    saveBrainstorm(storage, '/repo/a', saved);
    expect(loadBrainstorm(storage, '/repo/a')).toEqual(saved);
    expect(loadBrainstorm(storage, '/repo/b')).toBeNull();
    clearBrainstorm(storage, '/repo/a');
    expect(loadBrainstorm(storage, '/repo/a')).toBeNull();
  });

  test('broken data and blocked storage are ignored', () => {
    const key = brainstormStorageKey('/repo');
    for (const raw of ['{not json', '[]', '{"messages": "x"}', '{"messages": [{"role": "system", "content": "x"}]}', '{"messages": []}']) {
      expect(loadBrainstorm(memoryStorage({ [key]: raw }), '/repo')).toBeNull();
    }
    const badTurn = JSON.stringify({ ...saved, turn: { reply: 'x' } });
    expect(loadBrainstorm(memoryStorage({ [key]: badTurn }), '/repo')).toEqual({ ...saved, turn: null });
    expect(loadBrainstorm(brokenStorage, '/repo')).toBeNull();
    expect(loadBrainstorm(null, '/repo')).toBeNull();
    expect(() => saveBrainstorm(brokenStorage, '/repo', saved)).not.toThrow();
    expect(() => clearBrainstorm(brokenStorage, '/repo')).not.toThrow();
  });

  test('typing effect defaults on and remembers the choice', () => {
    const storage = memoryStorage();
    expect(loadTypewriterPref(storage)).toBe(true);
    saveTypewriterPref(storage, false);
    expect(loadTypewriterPref(storage)).toBe(false);
    saveTypewriterPref(storage, true);
    expect(loadTypewriterPref(storage)).toBe(true);
    expect(loadTypewriterPref(brokenStorage)).toBe(true);
    expect(() => saveTypewriterPref(brokenStorage, false)).not.toThrow();
  });
});

describe('chat -> confirm -> start flow', () => {
  test('multi-turn transcript grows and the full history is sent each turn', async () => {
    const api = fakeApi([turnResult('What command proves it works?', false), turnResult('Ready to build.', true)]);

    const first = await sendBrainstormTurn(api, [], 'Build a todo app', 'web_app');
    expect(first.messages).toHaveLength(2);
    expect(canLaunch(first.turn.blueprint)).toBe(false);
    expect(api.brainstormChat).toHaveBeenLastCalledWith({
      messages: [{ role: 'user', content: 'Build a todo app' }], scenario: 'web_app',
    });

    const second = await sendBrainstormTurn(api, first.messages, 'npm test', 'web_app');
    expect(second.messages.map((m) => m.role)).toEqual(['user', 'assistant', 'user', 'assistant']);
    expect(second.messages[3].content).toBe('Ready to build.');
    expect(api.brainstormChat).toHaveBeenLastCalledWith(expect.objectContaining({ messages: first.messages.concat({ role: 'user', content: 'npm test' }) }));
    expect(canLaunch(second.turn.blueprint)).toBe(true);
  });

  test('retry resends the last user turn once and replaces the fallback reply', async () => {
    const history = [
      { role: 'user' as const, content: 'Build a todo app' },
      { role: 'assistant' as const, content: 'Offline draft.' },
    ];
    expect(retryTranscript(history)).toEqual([history[0]]);
    expect(retryTranscript([history[0]])).toEqual([history[0]]);
    expect(retryTranscript([])).toBeNull();
    expect(retryTranscript([history[1]])).toBeNull();

    const api = fakeApi([turnResult('Live reply.', false)]);
    const result = await retryBrainstormTurn(api, history, 'web_app', 'en');
    expect(api.brainstormChat).toHaveBeenLastCalledWith({ messages: [history[0]], scenario: 'web_app', locale: 'en', });
    expect(result.messages).toEqual([history[0], { role: 'assistant', content: 'Live reply.' }]);
    await expect(retryBrainstormTurn(api, [], null)).rejects.toThrow();
  });

  test('the lineup L0 model choice is sent with each turn', async () => {
    const api = fakeApi([turnResult('ok', false), turnResult('ok', false)]);
    const lineup: RecommendedLineup = {
      ...LINEUP, roles: { brainstorm_and_final_gate: 'codex_sub', bulk_worker: 'dsh_opencode' },
      model_overrides: { brainstorm_and_final_gate: 'codex_sub:gpt-6.2-astra@xhigh', bulk_worker: 'dsh_opencode:x@max' },
    };
    await sendBrainstormTurn(api, [], 'Add CSV export', null, 'en', lineup);
    expect(api.brainstormChat).toHaveBeenLastCalledWith({
      messages: [{ role: 'user', content: 'Add CSV export' }], scenario: null, locale: 'en',
      model_overrides: { brainstorm_and_final_gate: 'codex_sub:gpt-6.2-astra@xhigh' },
    });

    // Without an explicit model the L0 provider is sent so the server picks that provider's configured model.
    await sendBrainstormTurn(api, [], 'Add CSV export', null, 'en', { ...lineup, model_overrides: undefined });
    expect(api.brainstormChat).toHaveBeenLastCalledWith(expect.objectContaining({
      role_providers: { brainstorm_and_final_gate: 'codex_sub' },
    }));
  });
});

describe('GuidedBrainstormStep render', () => {
  function render(locale: 'en' | 'zh'): string {
    return renderToStaticMarkup(
      createElement(GuidedBrainstormStep, { locale, lineup: LINEUP, onLaunched: () => {}, api: fakeApi([]) }),
    );
  }

  test('launch bar is absent before a blueprint is ready', () => {
    expect(render('en')).not.toContain('guided-launch-bar');
  });

  test('opens with one sentence box, a few examples and the rest folded away', () => {
    const zh = render('zh');
    expect(zh).toContain('简要描述目标需求');
    expect(zh).toContain('更多灵感');
    expect(zh).toContain('<details class="guided-brainstorm__more">');
    for (const item of BRAINSTORM_SCENARIOS) expect(zh).toContain(item.title_zh);
    const featuredEnd = zh.indexOf('<details');
    for (const item of BRAINSTORM_SCENARIOS) {
      const position = zh.indexOf(item.title_zh);
      expect(position < featuredEnd).toBe(FEATURED_SCENARIO_IDS.includes(item.id));
    }
    expect(FEATURED_SCENARIO_IDS.length).toBeGreaterThanOrEqual(3);
    expect(FEATURED_SCENARIO_IDS.length).toBeLessThanOrEqual(4);
    const en = render('en');
    expect(en).toContain('Tell me in one sentence what you want to make');
  });

  test('the first screen also takes a pasted RFC, without clicking anything first', () => {
    const en = render('en');
    expect(en).toContain(MESSAGES.en.guided.pasteRfc.title);
    expect(en).toContain('rfc-step__markdown');
    expect(en).toContain(`placeholder="${MESSAGES.en.guided.pasteRfc.hint}"`);
    expect(en.indexOf(MESSAGES.en.guided.brainstorm.openTitle)).toBeLessThan(en.indexOf(MESSAGES.en.guided.pasteRfc.title));
    expect(render('zh')).toContain(MESSAGES.zh.guided.pasteRfc.title);
  });

  test('the blueprint shows all five checklist items as not discussed yet', () => {
    const en = render('en');
    for (const label of Object.values(MESSAGES.en.guided.brainstorm.items)) expect(en).toContain(label);
    expect(en.match(/guided-brainstorm__item--open/g)).toHaveLength(5);
    expect(en).not.toContain('Typing effect');
  });

  test('scenario openers are one natural sentence', () => {
    expect(BRAINSTORM_SCENARIOS.map((item) => item.id)).toEqual([
      'new_feature', 'bug_fix', 'refactor', 'add_tests', 'web_app', 'performance',
      'ui_redesign', 'dependency_upgrade', 'write_docs', 'script_or_data', 'not_sure',
    ]);
    for (const item of BRAINSTORM_SCENARIOS) {
      expect(item.prompt_en).not.toContain('\n');
      expect(item.prompt_zh).not.toContain('\n');
    }
  });

  test('blueprint copy avoids jargon and keeps English ASCII', () => {
    const jargon = /RFC|readiness|deliverable|就绪度|交付物/i;
    for (const locale of ['en', 'zh'] as const) {
      const labels = MESSAGES[locale].guided.brainstorm;
      const texts = Object.entries(labels).flatMap(([, value]) => {
        if (typeof value === 'function') return [String((value as (...args: unknown[]) => string)('x', 'y'))];
        if (typeof value === 'object') return Object.values(value as Record<string, string>);
        return [value as string];
      });
      for (const text of texts) {
        expect(text).not.toMatch(jargon);
        if (locale === 'en') expect(/^[\x20-\x7e]*$/.test(text), text).toBe(true);
      }
    }
  });

  test('renders assistant replies as formatted Markdown while keeping user turns plain text', () => {
    const assistantMarkup = renderToStaticMarkup(
      createElement(BrainstormTurn, {
        message: {
          role: 'assistant',
          content: '已理解你的**核心目标**，请运行 `pytest` 验证：\n\n- 选项一\n- 选项二',
        },
      }),
    );
    expect(assistantMarkup).toContain('<strong>核心目标</strong>');
    expect(assistantMarkup).toContain('<code>pytest</code>');
    expect(assistantMarkup).toContain('<ul><li>选项一</li><li>选项二</li></ul>');
    expect(assistantMarkup).not.toContain('**核心目标**');

    const userMarkup = renderToStaticMarkup(
      createElement(BrainstormTurn, { message: { role: 'user', content: '**keep raw**' }, }),
    );
    expect(userMarkup).toContain('**keep raw**');
    expect(userMarkup).not.toContain('<strong>');
  });
});

/** Switches a checkbox on or off. */
const tick = (node: TestNode, checked: boolean) => act(async () => {
  (reactProps(node).onChange as (event: object) => void)({ currentTarget: { checked } });
});

function findNode(root: TestNode, predicate: (node: TestNode, props: Record<string, unknown>) => boolean): TestNode | undefined {
  return collectElements(root, node => predicate(node, reactProps(node)))[0];
}

const RFC = '# Health endpoint\n\n## Goals\n- Provide a health endpoint.\n\n## Constraints\n- Keep the server.\n\n'
  + '## Verification & Acceptance Criteria\n1. The tests pass.\n\n```bash\npython -m unittest\n```\n';
const readiness: RfcReadinessResult = {
  score: 100, safe_for_overnight: true, missing_sections: [], warnings: [], detected_commands: ['python -m unittest'],
};
const small = { mode: 'overnight' as const, preset: null, size: 'small' as const,
  lineup: { roles: LINEUP.roles, model_overrides: {}, size: 'small' as const }, reason_code: 'small_eco',
  explanation_key: 'workflow.small_eco', fallback: false, size_changed: null, explanation_codes: ['size_estimated', 'small_eco'],
  substitutions: [], flow: 'lean' as const, flow_reason: 'small_rfc_has_verification' };

function blankSession(): GuidedSession {
  return {
    schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
    workflow: { mode: null, lineup: { roles: {}, model_overrides: {} }, preset: null, panel_enabled: false, launch_request_id: null },
    open_human_gate: null, open_drawer: null,
  };
}

/** A session that opens on the paste lane with this text already in it. */
function pasteSession(text = RFC): GuidedSession {
  const saved = blankSession();
  saved.brainstorm.guided_entry = 'paste';
  saved.brainstorm.guided_pasted_rfc = text;
  return saved;
}

/** A session whose run-1 stopped with this context and is being revised from `draft`. */
function stoppedSession(draft: string, context: object): GuidedSession {
  const session = blankSession();
  session.active_run_id = 'run-1';
  session.brainstorm.latest_rfc_draft = draft;
  session.brainstorm.replan_contexts = { 'run-1': JSON.stringify(context) };
  session.workflow = { ...session.workflow, mode: 'overnight', lineup: small.lineup };
  return session;
}

/** A paste-lane session whose launch was sent but never answered. */
function pendingSession(pending: { launch_request_id: string; lineup: GuidedSession['workflow']['lineup'] }): GuidedSession {
  const session = pasteSession();
  session.workflow = { ...session.workflow, mode: 'overnight', launch_request_id: pending.launch_request_id,
    guided_pending_launch: JSON.stringify(pending), lineup: pending.lineup };
  return session;
}

/** Mounts the step on a session-backed host; every timer is fake, so `settle` decides when saves and checks land. */
async function mount(initial: GuidedSession, extra: Partial<GuidedBrainstormStepProps> = {}, initialBudget: BudgetProfile = 'eco',
  l0Models: { models: object[]; auto_selected: string | null } = { models: [], auto_selected: null }) {
  vi.stubGlobal('crypto', { randomUUID: () => 'paste-key' });
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
  const renderBar = vi.spyOn(launchBarModule, 'GuidedLaunchBar');
  const localStorage = memoryStorage();
  const state = { session: structuredClone(initial) };
  const services = {
    getGuidedSession: vi.fn(async () => structuredClone(state.session)),
    saveGuidedSession: vi.fn(async (patch: Record<string, unknown>) => {
      const merge = (base: Record<string, unknown>, next: Record<string, unknown>): Record<string, unknown> =>
        Object.fromEntries([...new Set([...Object.keys(base), ...Object.keys(next)])].map((key) => {
          const [left, right] = [base[key], next[key]];
          const objects = right && typeof right === 'object' && !Array.isArray(right) && left && typeof left === 'object';
          return [key, key in next ? objects ? merge(left as Record<string, unknown>, right as Record<string, unknown>) : right : left];
        }));
      state.session = merge(state.session as unknown as Record<string, unknown>, patch) as unknown as GuidedSession;
      return structuredClone(state.session);
    }), resetGuidedSession: vi.fn(), getL0Models: vi.fn(async (_signal?: AbortSignal) => l0Models),
    getModelCatalog: vi.fn(async (_signal?: AbortSignal) => ({ ...BUILTIN_MODEL_CATALOG, cache: {} })),
    getLineupProfiles: vi.fn(async () => ({ profiles: [], last_used: null })), saveLineupProfile: vi.fn(),
    deleteLineupProfile: vi.fn(), saveLastUsedLineup: vi.fn(async () => ({ profiles: [], last_used: null })),
    checkRfc: vi.fn(async () => readiness), recommendBlueprint: vi.fn<BatonApiClient['recommendBlueprint']>()
      .mockImplementation(async () => ({ recommendation: structuredClone(small), readiness })),
    getRolesConfig: vi.fn(async () => ({ budget_profile: initialBudget })),
    proposeBindings: vi.fn<() => Promise<ProposeBindingsResponse>>(),
  };
  const api = fakeApi([]);
  const onLaunched = vi.fn();
  const element = () => createElement(GuidedBrainstormStep, {
    locale: 'en', lineup: LINEUP, onLaunched, api, projectPath: '/repo', services: services as never, ...extra,
  });
  const open = () => mountDom(element(), {
    setup: ({ win }) => { Object.assign(win, { localStorage, matchMedia: () => ({ matches: true }) }); },
  });
  let dom = await open();
  const find = (name: string) => findNode(dom.container, (_node, props) =>
    typeof props.className === 'string' && props.className.split(' ').includes(name));
  const byClass = (name: string) => {
    const node = find(name);
    if (!node) throw new Error(`Expected .${name} in: ${dom.container.textContent}`);
    return node;
  };
  const settle = async (times = 1) => {
    for (let count = 0; count < times; count += 1) await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  };
  const call = async (name: string, handler: string, event?: unknown) => act(async () => {
    (reactProps(byClass(name))[handler] as (event?: unknown) => void)(event);
  });
  const confirm = async () => {
    await call('guided-launch-bar__confirm-start', 'onClick');
    await settle();
  };
  const openDialog = () => findNode(dom.container, (node) =>
    node.nodeName === 'DIALOG' && (node as unknown as { open?: boolean }).open === true);
  const type = async (value: string) => call('rfc-step__markdown', 'onChange', { currentTarget: { value } });
  return {
    get container() { return dom.container; },
    get doc() { return dom.doc; },
    services, api, onLaunched, state, renderBar, find, byClass, openDialog, settle, call, type,
    /** Pastes the RFC and waits for its check and its recommendation. */
    paste: async () => {
      await type(RFC);
      await settle(2);
    },
    /** Sends one chat message. */
    say: async (value: string) => {
      await call('guided-brainstorm__input', 'onChange', { target: { value }, currentTarget: { value } });
      await call('guided-brainstorm__composer', 'onSubmit', { preventDefault() {} });
      await settle();
    },
    openConfirmation: async () => {
      await call('action-dock__primary', 'onClick');
      expect(openDialog()).toBeDefined();
    },
    /** Starts a build with its two clicks: the start button, then the confirmation. */
    launch: async () => {
      await call('action-dock__primary', 'onClick');
      await confirm();
    },
    confirm,
    /** Keeps the next save waiting until the returned gate resolves. */
    holdSave: () => {
      const gate = deferred();
      const save = services.saveGuidedSession.getMockImplementation()!;
      services.saveGuidedSession.mockImplementationOnce((patch) => gate.promise.then(() => save(patch)));
      return gate;
    },
    rerender: async (next: Partial<GuidedBrainstormStepProps>) => {
      extra = { ...extra, ...next };
      await dom.render(element());
    },
    /** Reloads the page; the session and the browser storage stay. */
    remount: async () => {
      dom.unmount();
      dom = await open();
    },
  };
}

/** Mounts a session with a saved draft and waits for its check and its recommendation. */
async function mountSettled(saved: GuidedSession, props?: Partial<GuidedBrainstormStepProps>, ticks = 2) {
  const lane = await mount(saved, props);
  await lane.settle(ticks);
  return lane;
}

/** Mounts a new session and pastes the RFC. */
async function mountPasted(extra?: Partial<GuidedBrainstormStepProps>) {
  const lane = await mount(blankSession(), extra);
  await lane.paste();
  return lane;
}

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

test.each(['models', 'catalog', 'both', 'error'])('retry pending blueprint reads: %s', async mode => {
  const lane = await mount(blankSession());
  const { getL0Models, getModelCatalog } = lane.services;
  const old = deferred<never>();
  if (mode !== 'models') getModelCatalog.mockReturnValueOnce(deferred<never>().promise);
  if (mode !== 'catalog') getL0Models.mockReturnValueOnce(old.promise);
  await lane.rerender({ providersVersion: 1 });
  const retry = () => findButton(lane.byClass('l0-model-switcher'), MESSAGES.en.guided.m3.l0Model.retry);
  await lane.call('guided-brainstorm__input', 'onChange', { target: { value: 'Draft' } });
  await lane.settle(7);
  expect(retry()).toBeUndefined();
  if (mode === 'error') await act(async () => old.reject(Error('offline')));
  else await lane.settle();
  expect(getL0Models).toHaveBeenCalledTimes(2);
  expect(getModelCatalog).toHaveBeenCalledTimes(2);
  if (mode === 'both') getL0Models.mockReturnValueOnce(deferred<never>().promise);
  await clickNode(retry()!);
  for (const [read, skipped] of [[getL0Models, 'catalog'], [getModelCatalog, 'models']] as const) {
    expect(read).toHaveBeenCalledTimes(mode === skipped ? 2 : 3);
    expect(read.mock.calls[1][0]?.aborted).toBe(mode !== skipped);
  }
  if (mode !== 'catalog') await act(async () => old.reject(Error('late')));
  expect(retry()).toBeUndefined();
  if (mode === 'both') {
    await lane.settle(7);
    expect(retry()).toBeUndefined();
    await lane.settle();
    await clickNode(retry()!);
    expect(getModelCatalog).toHaveBeenCalledTimes(3);
  }
  expect(reactProps(lane.byClass('guided-brainstorm__send')).disabled).toBe(false);
  expect(lane.state.session.brainstorm.guided_input).toBe('Draft');
});

test.each(['first load', 'refresh', 'failed refresh', 'upgrade success', 'upgrade failure'])('wait for the effort catalog on %s', async mode => {
  const spec = 'codex_sub:gpt-6.2-astra@high';
  const lane = await mount(blankSession(), {}, 'balanced', {
    models: [{ provider: 'codex_sub', model: 'gpt-6.2-astra', effort: 'high', spec, label: 'Astra' }], auto_selected: spec,
  });
  const catalog = deferred<Response>();
  const data = (name: string) => Response.json({ ...BUILTIN_MODEL_CATALOG, cache: {},
    models: [{ ...BUILTIN_MODEL_CATALOG.models[0], id: name }], provider_display_names: { upgrade_test: name } });
  const client = new BatonApiClient('', vi.fn<typeof fetch>().mockReturnValueOnce(catalog.promise).mockResolvedValue(data('new')));
  client.mode = 'local';
  const { getModelCatalog, getL0Models } = lane.services;
  getModelCatalog.mockImplementationOnce(signal => client.getModelCatalog(signal));
  if (mode === 'first load') await lane.remount();
  else await lane.rerender({ providersVersion: 1 });
  const disabled = () => reactProps(lane.byClass('l0-model-switcher__effort')).disabled;
  expect(disabled()).toBe(true);
  if (mode.startsWith('upgrade')) {
    lane.api.brainstormChat.mockResolvedValueOnce(turnResult('Ready', true, { rfc_markdown: RFC, recommendation: small }));
    await lane.say('Build it');
    await lane.settle(2);
    await act(async () => lane.renderBar.mock.lastCall![0].onCatalogUpdated!(await client.getModelCatalog()));
    expect(getModelCatalog.mock.calls[1][0]?.aborted).toBe(true);
    expect(getL0Models.mock.calls[1][0]?.aborted).toBe(false);
    expect(disabled()).toBe(false);
  }
  await act(async () => mode === 'failed refresh' || mode === 'upgrade failure'
    ? catalog.reject(Error('offline'))
    : catalog.resolve(mode === 'upgrade success' ? data('old') : Response.json({ ...BUILTIN_MODEL_CATALOG, cache: {} })));
  if (mode.startsWith('upgrade')) {
    expect(lane.renderBar.mock.lastCall![0].catalog.models[0].id).toBe('new');
    expect(formatProviderDisplay('upgrade_test')).toBe('new');
  }
  expect(disabled()).toBe(false);
  expect(lane.state.session.brainstorm.selected_l0_model).toBeFalsy();
});

test.each([16, 1200, 3000])('typing a draft leaves the model picker alone until a cooldown ends, and its choice still saves (%i)', async size => {
  const now = vi.spyOn(Date, 'now').mockReturnValue(1_000_000);
  let reads = 0;
  const option = { provider: 'codex_sub', model: 'gpt-6.2-astra', effort: 'high', spec: 'codex_sub:gpt-6.2-astra@high',
    get label() { reads += 1; return 'Astra'; } };
  const others = Array.from({ length: size - 1 }, (_, i) => ({
    provider: 'gemini_sub', model: `other-${i}`, spec: `gemini_sub:other-${i}@high`, effort: 'high', label: `Other ${i}`,
  }));
  const lane = await mount(blankSession(), { quotas: [{ provider: 'codex_sub', cooldown_until: 1010 }] }, 'balanced',
    { models: [option, ...others], auto_selected: null });
  await lane.call('l0-model-switcher__select', 'onClick');
  const row = () => findNode(lane.doc.body, (_node, props) => props['data-model-picker-option'] === option.spec)!;
  const readsAfterTyping = async (value: string, ms: number) => {
    now.mockReturnValue(ms);
    reads = 0;
    await lane.call('guided-brainstorm__input', 'onChange', { target: { value } });
    return reads;
  };
  expect(await readsAfterTyping('A', 1_000_000)).toBe(0);
  expect(await readsAfterTyping('AB', 1_005_000)).toBe(0);
  expect(row().textContent).toContain(MESSAGES.en.modelPicker.cooldown);
  expect(await readsAfterTyping('ABC', 1_011_000)).toBeGreaterThan(0);
  expect(row().textContent).not.toContain(MESSAGES.en.modelPicker.cooldown);
  await lane.rerender({ workspaceSwitchPending: true });
  await clickNode(row());
  await lane.rerender({ workspaceSwitchPending: false });
  expect(lane.state.session.brainstorm.selected_l0_model).toBeNull();
  await lane.call('l0-model-switcher__select', 'onClick');
  await clickNode(row());
  await lane.settle();
  expect(lane.state.session.brainstorm).toMatchObject({ selected_l0_model: option.spec, guided_input: 'ABC' });
});

test('formatting costs come from the option, else from the first catalog entry of its model', async () => {
  const renderPaste = vi.spyOn(rfcStepModule, 'RfcStep');
  const [entry] = BUILTIN_MODEL_CATALOG.models;
  const option = { provider: 'codex_sub', model: entry.id, effort: 'high', spec: 'one', label: 'One' };
  const lane = await mount(blankSession(), {}, 'balanced', { auto_selected: null,
    models: [option, { ...option, spec: 'two', cost_tier: 'standard' }, { ...option, spec: 'three', model: 'unknown' }] });
  lane.services.getModelCatalog.mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {},
    models: [{ ...entry, cost_tier: 'eco' }, { ...entry, cost_tier: 'flagship' }] });
  await lane.rerender({ providersVersion: 1 });
  expect(renderPaste.mock.lastCall![0].models!.map((model) => model.cost_tier)).toEqual(['eco', 'standard', undefined]);
});

test.each(['retry', 'option'])('%s sends only its own text and keeps the latest draft', async (action) => {
  const api = fakeApi([turnResult('First reply', false)]);
  if (action === 'retry') api.brainstormChat.mockRejectedValueOnce(new Error('offline'));
  const lane = await mount(blankSession(), { api });
  const edit = (value: string) => lane.call('guided-brainstorm__input', 'onChange', { target: { value } });
  const input = () => reactProps(lane.byClass('guided-brainstorm__input')).value;
  await lane.say('Build it');
  await edit('My next message');
  const reply = deferred<BrainstormTurnResult>();
  api.brainstormChat.mockReturnValueOnce(reply.promise);
  expect(reactProps(lane.byClass('guided-brainstorm__' + action)).disabled).not.toBe(true);
  await lane.call('guided-brainstorm__' + action, 'onClick');
  expect(input()).toBe('My next message');
  const messages = [{ role: 'user', content: 'Build it' }];
  if (action === 'option') messages.push({ role: 'assistant', content: 'First reply' }, { role: 'user', content: 'Me' });
  expect(api.brainstormChat).toHaveBeenLastCalledWith(expect.objectContaining({ messages }));
  const latest = action === 'retry' ? 'Revised draft' : '';
  await edit(latest);
  await act(async () => action === 'retry' ? reply.resolve(turnResult('Done', false)) : reply.reject(new Error('offline')));
  await lane.settle();
  expect(input()).toBe(latest);
  await lane.remount();
  expect(input()).toBe(latest);
});

test.each(['full motion', 'reduced motion', 'typing effect off'])('a new reply prepares typing frames only to play them: %s', async (setting) => {
  const reply = 'A reply long enough to type out over several frames.';
  const lane = await mount(blankSession(), { api: fakeApi([turnResult(reply, false)]) });
  lane.doc.documentElement.dataset.motion = setting === 'reduced motion' ? 'reduced' : 'full';
  if (setting === 'typing effect off') saveTypewriterPref(window.localStorage, false);
  const match = vi.spyOn(String.prototype, 'match');
  await lane.say('Build it');
  // Splitting the whole reply into characters and words is the first step of preparing frames.
  const splits = match.mock.calls.filter(([pattern], call) => String(match.mock.contexts[call]) === reply
    && pattern instanceof RegExp && pattern.global).length;
  match.mockRestore();
  const transcript = () => lane.byClass('guided-brainstorm__transcript').textContent;
  expect(splits).toBe(setting === 'full motion' ? 1 : 0);
  if (setting === 'full motion') {
    expect(transcript()).not.toContain(reply);
    await lane.settle(10);
  }
  expect(transcript()).toContain(reply);
});

test('pressing Enter with IME keyCode 229 does not submit even when isComposing is false', async () => {
  const api = fakeApi([turnResult('First reply', false)]);
  const lane = await mount(blankSession(), { api });
  await lane.call('guided-brainstorm__input', 'onChange', { target: { value: 'nihao' } });

  const imePreventDefault = vi.fn();
  await lane.call('guided-brainstorm__input', 'onKeyDown', {
    key: 'Enter',
    shiftKey: false,
    keyCode: 229,
    nativeEvent: { isComposing: false },
    preventDefault: imePreventDefault,
  });
  expect(imePreventDefault).not.toHaveBeenCalled();
  expect(api.brainstormChat).not.toHaveBeenCalled();

  const submitPreventDefault = vi.fn();
  await lane.call('guided-brainstorm__input', 'onKeyDown', {
    key: 'Enter',
    shiftKey: false,
    keyCode: 13,
    nativeEvent: { isComposing: false },
    preventDefault: submitPreventDefault,
  });
  await lane.settle();
  expect(submitPreventDefault).toHaveBeenCalledOnce();
  expect(api.brainstormChat).toHaveBeenCalledOnce();
});

test.each(['en', 'zh'] as const)('changing a checklist item replaces the exact %s prefix after switching languages', async locale => {
  const lane = await mount(blankSession(), { locale, api: fakeApi([turnResult('Draft', false)]) });
  await lane.say('Build it');
  const body = 'Keep this\n    spacing';
  await lane.call('guided-brainstorm__input', 'onChange', { target: { value: body } });
  vi.stubGlobal('requestAnimationFrame', vi.fn());
  await lane.call('guided-brainstorm__item-edit', 'onClick');
  const next = locale === 'en' ? 'zh' : 'en';
  await lane.rerender({ locale: next });
  await lane.call('guided-brainstorm__item-edit', 'onClick');
  await lane.settle();
  const labels = MESSAGES[next].guided.brainstorm;
  expect(lane.state.session.brainstorm.guided_input).toBe(labels.editPrefill(labels.items.what) + body);
});

test('mounted step preserves, restores, launches once, and replans with failure context', async () => {
  const recommendation = { mode: 'overnight' as const, preset: null, size: 'medium' as const,
    lineup: { roles: LINEUP.roles, model_overrides: {}, size: 'medium' as const }, reason_code: 'medium_relay',
    explanation_key: 'workflow.medium_relay', fallback: false, size_changed: null,
    explanation_codes: ['medium_relay'], substitutions: [], panelists: [], panel_blocked: null };
  const first = turnResult('First response', true, { offline: false, provider_used: 'one', responding_model: 'first-model', recommendation });
  const failed = turnResult('Please retry', true, { ...first, reply: 'Please retry', error: 'timeout', retryable: true,
    responding_model: null, blueprint: { ...first.blueprint, title: 'Incorrect replacement' } });
  const second = turnResult('Revised response', true, { ...first, reply: 'Revised response', responding_model: 'second-model' });
  const results = [first, failed, second];
  const api = { ...fakeApi([]), brainstormChat: vi.fn(async (request: Parameters<GuidedBrainstormApi['brainstormChat']>[0]) => {
    const result = results.shift()!;
    Object.assign(lane.state.session.brainstorm, { messages: [...request.messages, { role: 'assistant', content: result.reply }],
      checklist: result.guide.checklist, latest_rfc_draft: result.rfc_markdown, has_online_draft: true });
    return result;
  }) };
  const lane = await mount(blankSession(), { api }, 'balanced', { models: [
    { provider: 'one', model: 'first', effort: 'high', spec: 'one:first@high', label: 'First' },
    { provider: 'two', model: 'second', effort: 'high', spec: 'two:second@high', label: 'Second' },
  ], auto_selected: 'one:first@high' });
  vi.stubGlobal('crypto', { randomUUID: () => 'one-launch-id' });
  await lane.say('Build it');
  expect(lane.container.textContent).toContain('Todo app');
  expect(lane.container.textContent).toContain('first-model');
  await lane.call('l0-model-switcher__select', 'onClick');
  const option = findNode(lane.doc.body, (_node, props) => props['data-model-picker-option'] === 'two:second@high');
  expect(option).toBeDefined();
  await clickNode(option!);
  await lane.say('Change it');
  expect(lane.container.textContent).toContain('Todo app');
  expect(lane.container.textContent).not.toContain('Incorrect replacement');
  expect(lane.container.textContent).toContain('Try again');
  await lane.call('guided-brainstorm__retry', 'onClick');
  await lane.settle();
  expect(api.brainstormChat).toHaveBeenLastCalledWith(expect.objectContaining({ requested_l0_model: 'two:second@high' }));
  expect(lane.container.textContent).toContain('second-model');
  expect(lane.container.textContent).toContain('Recommended plan');
  expect(lane.state.session.brainstorm.guided_turn_snapshot).toBeTruthy();
  await lane.remount();
  expect(lane.container.textContent).toContain('Todo app');
  expect(lane.container.textContent).toContain('second-model');
  expect(lane.byClass('l0-model-switcher__select').textContent).toContain('Second');
  expect(lane.container.textContent).toContain('Recommended plan');
  // The recommendation card sits under the chat, not in the narrow blueprint sidebar.
  let cardParent = lane.byClass('guided-launch-bar').parentNode;
  while (cardParent && !String(reactProps(cardParent).className ?? '').startsWith('guided-brainstorm__')) {
    cardParent = cardParent.parentNode;
  }
  expect(reactProps(cardParent!).className).toBe('guided-brainstorm__chat');

  await tick(findNode(lane.container, (node, props) => node.nodeName === 'INPUT'
    && props.type === 'checkbox' && props.checked === false && props.role === 'switch')!, true);
  api.startRun.mockRejectedValueOnce(new ApiError(409, 'Panel unavailable', { code: 'LAUNCH_PREFLIGHT',
    codes: ['synthesizer_credentials_missing'], fallback: { ...recommendation, size: 'large', fallback: true,
      reason_code: 'synthesizer_credentials_missing', explanation_codes: ['synthesizer_credentials_missing'] } }));
  await lane.call('action-dock__primary', 'onClick');
  expect(api.startRun).not.toHaveBeenCalled();
  await lane.confirm();
  expect(lane.container.textContent).toContain(MESSAGES.en.guided.m3.recommendation.reasons.synthesizer_credentials_missing);
  expect(findNode(lane.container, (node, props) => node.nodeName === 'INPUT' && props.type === 'checkbox'
    && props.disabled === true && typeof props['aria-describedby'] === 'string')).toBeDefined();
  api.startRun.mockClear();
  const start = deferred<{ run_id: string }>();
  api.startRun.mockReturnValue(start.promise);
  await lane.call('action-dock__primary', 'onClick');
  await act(async () => {
    const click = reactProps(lane.byClass('guided-launch-bar__confirm-start')).onClick as () => void;
    click();
    click();
  });
  await lane.settle();
  expect(api.startRun).toHaveBeenCalledOnce();
  expect(api.startRun).toHaveBeenCalledWith(expect.objectContaining({ launch_request_id: 'one-launch-id' }));
  expect(reactProps(lane.byClass('guided-launch-bar__confirm-start')).disabled).toBe(true);
  await act(async () => { start.resolve({ run_id: 'run-42' }); });
  expect(lane.onLaunched).toHaveBeenCalledOnce();
  unmountAll();

  const { session } = lane.state;
  lane.state.session = { ...session, active_run_id: 'run-42', active_stage: 'blueprint',
    brainstorm: { ...session.brainstorm, replan_contexts: { 'run-42': JSON.stringify({
      run_summary: 'Build failed', failed_tasks: [{ id: 'T1', title: 'Tests' }], last_errors: { T1: 'pytest failed' },
    }) } }, workflow: { ...session.workflow, mode: 'overnight', lineup: { ...session.workflow.lineup, size: 'medium' } } };
  results.push(turnResult('Revised blueprint', true, { ...first, reply: 'Revised blueprint', responding_model: 'second-model',
    recommendation: { ...recommendation, mode: 'panel', size: 'large', size_changed: true,
      explanation_codes: ['previous_lineup_preserved'] } }));
  await lane.remount();
  const clearItems = collectElements(lane.container, (el) => (el.attributes.class ?? '').includes('guided-brainstorm__item--clear'));
  expect(clearItems).toHaveLength(5);
  expect(lane.container.textContent).toContain('Todo app');
  expect(findNode(lane.container, (_node, props) => props.className === 'guided-launch-bar')).toBeUndefined();
  await lane.say('Fix the tests');
  expect(api.brainstormChat).toHaveBeenLastCalledWith(expect.objectContaining({
    revision_context: { prior_rfc: first.rfc_markdown, requested_changes: 'Fix the tests' },
    failure_context: 'Build failed\nT1 — Tests\nT1: pytest failed',
    previous_lineup: expect.objectContaining({ roles: LINEUP.roles, size: 'medium' }),
  }));
  expect(findNode(lane.container, (_node, props) => props['data-current-size'] === 'medium')).toBeDefined();
  expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(true);
  expect(lane.container.textContent).toContain('cannot attach the stopped run');
});

test('start over asks first and only clears the conversation after confirming', async () => {
  const workspace = { path: '/repo', generation: 3 };
  const initial = { ...blankSession(), workspace };
  initial.brainstorm.guided_pasted_rfc = '# Old paste';
  const lane = await mount(initial, { api: fakeApi([turnResult('First response', false)]) }, 'balanced');
  const copy = MESSAGES.en.guided.brainstorm;
  const cleared = expect.objectContaining({ brainstorm: expect.objectContaining({ messages: [] }) });
  await lane.say('Build it');
  expect(lane.container.textContent).toContain('First response');

  await lane.call('guided-brainstorm__restart', 'onClick');
  expect(lane.container.textContent).toContain(copy.restartConfirm);
  expect(lane.container.textContent).toContain(copy.restartConfirmBody);
  expect(lane.container.textContent).toContain('First response');
  await lane.call('guided-brainstorm__restart-cancel', 'onClick');
  expect(lane.find('guided-brainstorm__restart-confirm')).toBeUndefined();
  expect(lane.container.textContent).toContain('First response');
  await lane.settle();
  expect(lane.services.resetGuidedSession).not.toHaveBeenCalled();

  for (const [failure, message] of [
    [new Error('Cannot reset'), 'Cannot reset'],
    [new ApiError(409, 'Changed', { code: 'BRAINSTORM_SESSION_CHANGED' }), MESSAGES.en.guided.m3.brainstorm.stale],
  ] as const) {
    lane.services.resetGuidedSession.mockRejectedValueOnce(failure);
    await lane.call('guided-brainstorm__restart', 'onClick');
    await lane.call('guided-brainstorm__restart-confirm', 'onClick');
    expect(lane.container.textContent).toContain('First response');
    expect(lane.container.textContent).toContain(message);
    expect(lane.container.textContent).not.toContain(MESSAGES.en.guided.m3.session.retrySave);
  }
  lane.services.resetGuidedSession.mockResolvedValueOnce(blankSession());
  await lane.call('guided-brainstorm__restart', 'onClick');
  await lane.call('guided-brainstorm__restart-confirm', 'onClick');
  await lane.settle();
  expect(lane.find('guided-brainstorm__restart-confirm')).toBeUndefined();
  expect(lane.container.textContent).not.toContain('First response');
  expect(lane.services.resetGuidedSession).toHaveBeenLastCalledWith(workspace, expect.objectContaining({
    active_run_id: null, brainstorm: expect.objectContaining({ messages: expect.any(Array) }),
  }));
  expect(lane.services.saveGuidedSession).not.toHaveBeenCalledWith(cleared, workspace);
  expect(reactProps(lane.byClass('rfc-step__markdown')).value).toBe('');
});

describe('paste RFC fast lane', () => {
  const launchCopy = MESSAGES.en.guided.m3.launch;
  const pasteCopy = MESSAGES.en.guided.pasteRfc;
  const workspace = { path: '/repo', generation: 1 };

  const budgetRecommendation = (budget: BudgetProfile, model: string) => ({
    ...small, size: 'medium' as const, flow: 'full' as const, flow_reason: 'size_not_small',
    reason_code: 'medium_relay', panelists: [], panel_blocked: null,
    lineup: { roles: LINEUP.roles, model_overrides: { planner: model }, size: 'medium' as const, budget },
  });

  test.each([false, true])('refreshes a pasted blueprint after saving defaults (customized=%s)', async (customized) => {
    const before = budgetRecommendation('balanced', 'claude_sub:claude-opus-5-5@high');
    const after = budgetRecommendation('eco', 'claude_sub:claude-sonnet-5-5@medium');
    const saved = pasteSession();
    saved.workflow.lineup = { ...before.lineup, ...(customized ? { customized } : {}) };
    const lane = await mount(saved, { defaultsVersion: 1 }, 'balanced');
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation: before, readiness });
    await lane.settle();
    expect(lane.services.recommendBlueprint).toHaveBeenCalledOnce();
    expect(lane.byClass('guided-launch-bar__team').textContent).toContain('Claude Opus 5.5');
    expect(lane.services.getRolesConfig).toHaveBeenCalledWith('defaults');
    lane.services.getRolesConfig.mockResolvedValue({ budget_profile: 'eco' });
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation: after, readiness });
    await lane.rerender({ defaultsVersion: 2 });
    expect(lane.services.recommendBlueprint).toHaveBeenCalledTimes(2);
    expect(lane.services.recommendBlueprint).toHaveBeenLastCalledWith(RFC, null, true);
    const visible = lane.byClass('guided-launch-bar__team').textContent;
    expect(visible).toContain(customized ? 'Claude Opus 5.5' : 'Claude Sonnet 5.5');
    expect(lane.container.textContent).toContain(customized ? 'Custom lineup - does not change with the budget profile'
      : 'Lineup recommended for "Eco" budget');
    const expected = customized ? { ...before.lineup, customized: true } : after.lineup;
    expect(lane.state.session.workflow.lineup).toEqual(expected);
    await lane.launch();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({ lineup: expected }));
    expect(lane.services.saveLastUsedLineup).toHaveBeenCalledWith(expect.objectContaining({
      roles: LINEUP.roles, model_overrides: customized ? before.lineup.model_overrides : {},
    }));
  });

  test('a team remembered from the last run follows Settings until it is edited here', async () => {
    const flags = { customized: true, remembered: true };
    const team = (model: string) => ({ roles: LINEUP.roles, model_overrides: { planner: model }, ...flags });
    const recommend = (model: string) => ({ ...budgetRecommendation('balanced', model), lineup: team(model) });
    const saved = pasteSession();
    saved.workflow.lineup = team('claude_sub:claude-opus-5-5@high');
    const lane = await mount(saved, { defaultsVersion: 1 }, 'balanced');
    // The setting changed while the page was closed, then again while it was open.
    for (const [version, model, label] of [[1, 'claude_sub:claude-sonnet-5-5@medium', 'Claude Sonnet 5.5'],
      [2, 'claude_sub:claude-fable-5-2@high', 'Claude Fable 5.2']] as const) {
      lane.services.recommendBlueprint.mockResolvedValue({ recommendation: recommend(model), readiness });
      await lane.rerender({ defaultsVersion: version });
      await lane.settle();
      expect(lane.byClass('guided-launch-bar__team').textContent).toContain(label);
      expect(lane.state.session.workflow.lineup).toMatchObject(team(model));
    }
    await act(async () => lane.renderBar.mock.lastCall![0].onLineupChange({
      ...LINEUP, ...team('claude_sub:claude-haiku-5-5'), roles: { ...LINEUP.roles },
    }));
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation: recommend('claude_sub:claude-opus-5-5@high'), readiness });
    await lane.rerender({ defaultsVersion: 3 });
    await lane.settle();
    expect(lane.byClass('guided-launch-bar__team').textContent).toContain('Claude Haiku 5.5');
    await lane.launch();
    expect(lane.state.session.workflow.lineup).toMatchObject({ customized: true, remembered: false });
  });

  test.each([['Lab lineup', false], ['Lab lineup', true], ['accepted upgrade', false], ['accepted upgrade', true]] as const)(
    'a %s stays on the card until it is launched (remembered team=%s)', async (kind, remembered) => {
    const recommendation = budgetRecommendation('balanced', 'claude_sub:claude-opus-5-5@high');
    if (remembered) Object.assign(recommendation.lineup, { customized: true, remembered: true, budget: undefined });
    const chosen = { roles: LINEUP.roles, model_overrides: { planner: 'claude_sub:claude-haiku-5-5@high' } };
    const saved = pasteSession();
    saved.workflow.lineup = recommendation.lineup;
    const lane = await mount(saved, { defaultsVersion: 1,
      ...(kind === 'Lab lineup' ? { labLineup: { token: 1, mode: 'overnight', ...chosen } } : {}) }, 'balanced');
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation, readiness });
    await lane.settle(2);
    if (kind === 'accepted upgrade') await act(async () => lane.renderBar.mock.lastCall![0].onUpgradesApplied!({ lineup: chosen }));
    // A look at Settings, then a new budget there; the Lab lineup is also saved, so it outlives a reload.
    for (const budget of ['balanced', 'eco'] as const) {
      lane.services.getRolesConfig.mockResolvedValue({ budget_profile: budget });
      await lane.rerender({ defaultsVersion: budget === 'eco' ? 3 : 2, labLineup: undefined });
      await lane.settle(2);
      if (kind === 'Lab lineup') await lane.remount();
      await lane.settle(2);
      expect(lane.byClass('guided-launch-bar__team').textContent).toContain('Claude Haiku 5.5');
      expect(lane.byClass('guided-launch-bar__lineup-budget').textContent).toBe(MESSAGES.en.guided.m3.launch.lineupCustomBudget);
    }
    await lane.launch();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({ lineup: expect.objectContaining(chosen) }));
  });

  test('a Lab lineup taken while revising replaces the team and nothing else', async () => {
    const chosen = { roles: LINEUP.roles, model_overrides: { planner: 'claude_sub:claude-haiku-5-5@high' } };
    const saved = stoppedSession(RFC, { run_id: 'run-1', run_summary: 'Build failed' });
    Object.assign(saved.brainstorm, { guided_entry: 'paste', guided_pasted_rfc: RFC });
    saved.workflow.mode = 'panel';
    const lane = await mountSettled(saved, { allowReplanLaunch: true, labLineup: { token: 1, mode: 'overnight', ...chosen } });
    expect(lane.container.textContent).not.toContain(MESSAGES.en.guided.m3.revision.inheritedWorkflow);
    await lane.launch();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({ mode: 'panel', lineup: expect.objectContaining(chosen) }));
    // The request for the revision knows by this that the team is not the parent's.
    expect(lane.state.session.workflow).toMatchObject({ mode: 'panel', lineup: { ...chosen, remembered: false } });
  });

  test.each([false, true])('models that Settings laid over a team are not remembered (revision=%s)', async (revision) => {
    const lineup = { roles: LINEUP.roles, model_overrides: { planner: 'claude_sub:claude-haiku-5-5' }, customized: true, remembered: true };
    const recommendation = { ...budgetRecommendation('balanced', ''), lineup };
    const saved = revision ? stoppedSession(RFC, { run_id: 'run-1', run_summary: 'Build failed' }) : pasteSession();
    Object.assign(saved.brainstorm, { guided_entry: 'paste', guided_pasted_rfc: RFC });
    saved.workflow = { ...saved.workflow, mode: 'overnight', lineup };
    const lane = await mount(saved, { allowReplanLaunch: revision }, 'balanced');
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation, readiness });
    await lane.settle(2);
    await lane.launch();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({
      lineup: expect.objectContaining({ model_overrides: lineup.model_overrides }) }));
    expect(lane.services.saveLastUsedLineup.mock.calls).toEqual(revision ? [] : [[expect.objectContaining({ model_overrides: {} })]]);
  });

  test('refreshes the chat blueprint with its model-assessed size and persists the new automatic team', async () => {
    const before = budgetRecommendation('balanced', 'claude_sub:claude-opus-5-5@high');
    const after = budgetRecommendation('eco', 'claude_sub:claude-sonnet-5-5@medium');
    const saved = blankSession();
    saved.brainstorm.latest_rfc_draft = RFC;
    saved.brainstorm.guided_turn_snapshot = JSON.stringify(turnResult('Ready', true, {
      rfc_markdown: RFC, recommendation: before,
      guide: { checklist: checklist(), question: '', options: [], size: 'medium' },
    }));
    saved.workflow.lineup = before.lineup;
    const lane = await mount(saved, { defaultsVersion: 1 }, 'balanced');
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation: before, readiness });
    await lane.settle();
    // Settings may have changed while the page was closed.
    expect(lane.services.recommendBlueprint.mock.calls[0]).toEqual([RFC, 'medium', true]);
    lane.services.recommendBlueprint.mockClear();
    lane.services.getRolesConfig.mockResolvedValue({ budget_profile: 'eco' });
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation: after, readiness });
    await lane.rerender({ defaultsVersion: 2 });
    expect(lane.services.recommendBlueprint.mock.calls).toEqual([[RFC, 'medium', true]]);
    expect(lane.byClass('guided-launch-bar__team').textContent).toContain('Claude Sonnet 5.5');
    expect(lane.state.session.workflow.lineup).toEqual(after.lineup);

    // An unfinished blueprint has no team to work out again, and the first one comes with the chat.
    const replies = [turnResult('Who is it for?', false), turnResult('Ready', true, { rfc_markdown: RFC, recommendation: before })];
    const early = await mount(blankSession(), { defaultsVersion: 1, api: fakeApi(replies) }, 'balanced');
    await early.say('Build it');
    await early.rerender({ defaultsVersion: 2 });
    await early.say('For me');
    expect(early.byClass('guided-launch-bar__team').textContent).toContain('Claude Opus 5.5');
    expect(early.services.recommendBlueprint).not.toHaveBeenCalled();
  });

  test('a replan confirms its own RFC bindings and a failed proposal leaves no rows', async () => {
    const command = 'python -m unittest';
    const criterion = { index: 1, text: 'The revised tests pass.' };
    const revisedRfc = RFC.replace('The tests pass.', criterion.text);
    const revised = stoppedSession(revisedRfc, { run_id: 'run-1', run_summary: 'Build failed' });
    Object.assign(revised.brainstorm, {
      guided_draft_parent_run_id: revised.active_run_id,
      guided_turn_snapshot: JSON.stringify(turnResult('Revised blueprint', true, {
        rfc_markdown: revisedRfc, recommendation: small,
      })),
    });
    const proposed = { criterion_index: criterion.index, criterion_text: criterion.text, gate_commands: [command] };
    const bindingTable = (lane: Awaited<ReturnType<typeof mount>>) => findNode(lane.container,
      (node, props) => node.nodeName === 'TABLE' && props['aria-label'] === launchCopy.bindingsTitle);
    const replan = await mount(revised, { allowReplanLaunch: true });
    await replan.rerender({ defaultsVersion: 1 });
    expect(replan.services.recommendBlueprint).not.toHaveBeenCalled();
    replan.services.proposeBindings.mockResolvedValue({ status: 'proposed', criteria: [criterion], commands: [command],
      bindings: [{ ...proposed, source: 'model_proposed' }], model: 'test:model', error: null });
    await replan.call('action-dock__primary', 'onClick');
    expect.soft(replan.services.proposeBindings).toHaveBeenCalledExactlyOnceWith(revisedRfc, expect.any(AbortSignal));
    expect.soft(bindingTable(replan)?.textContent ?? '').toContain(`1. ${criterion.text}`);
    await replan.confirm();
    expect.soft(replan.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      rfc_markdown: revisedRfc, criterion_bindings: [{ ...proposed, source: 'human_confirmed' }],
    }));

    const failed = await mount(blankSession());
    failed.services.proposeBindings.mockResolvedValue({ status: 'failed', criteria: [{ index: 1, text: 'The tests pass.' }],
      commands: [command], bindings: [], model: null, error: 'Proposal failed' });
    await failed.paste();
    await failed.call('action-dock__primary', 'onClick');
    expect(failed.container.textContent).toContain(launchCopy.bindingsUnavailable);
    expect.soft(Boolean(bindingTable(failed)), 'failed proposals render no table rows').toBe(false);
    await failed.confirm();
    expect(failed.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.not.objectContaining({
      criterion_bindings: expect.anything(),
    }));
    expect(failed.onLaunched).toHaveBeenCalledWith('run-42');
  });

  test.each(['chat', 'leaving', 'confirmation', 'cancelling'])('a late file cannot undo %s', async (action) => {
    const lane = await mountSettled(pasteSession());
    const text = deferred<string>();
    const file = { name: 'slow.md', type: 'text/plain', size: 100, text: () => text.promise };
    await lane.call('rfc-step__markdown', 'onDrop', { dataTransfer: { files: [file] }, preventDefault() {} });
    if (action === 'chat') await lane.call('guided-brainstorm__entry-switch', 'onClick');
    else if (action === 'leaving') {
      await lane.rerender({ active: false });
      await lane.rerender({ active: true });
    } else {
      await lane.openConfirmation();
      if (action === 'cancelling') {
        const back = findNode(lane.container, (node) => node.nodeName === 'BUTTON' && node.textContent === launchCopy.back);
        await clickNode(back!);
        expect(lane.openDialog()).toBeUndefined();
      }
    }
    await act(async () => text.resolve('Old file'));
    await lane.settle();
    expect(lane.state.session.brainstorm).toMatchObject({
      guided_entry: action === 'chat' ? 'chat' : 'paste', guided_pasted_rfc: RFC,
    });
  });

  test('the first screen takes a pasted or dropped RFC and launches it after one confirmation', async () => {
    const lane = await mount(blankSession());
    expect(lane.container.textContent).toContain(pasteCopy.title);
    expect(lane.container.textContent).toContain(MESSAGES.en.guided.brainstorm.openTitle);
    const dropped = (file: { name: string; type: string; size: number; text?: () => Promise<string> }) =>
      lane.call('rfc-step__markdown', 'onDrop', { dataTransfer: { files: [file], types: ['Files'] }, preventDefault() {} });
    await dropped({ name: 'shot.png', type: 'image/png', size: 10 });
    expect(lane.container.textContent).toContain(pasteCopy.dropNotText);
    await dropped({ name: 'plan.md', type: '', size: RFC.length, text: async () => RFC });
    await lane.settle(2);
    expect(lane.services.checkRfc).toHaveBeenCalledWith(RFC);
    expect(lane.services.recommendBlueprint).toHaveBeenCalledWith(RFC, null, false);
    expect(lane.find('guided-brainstorm__composer')).toBeUndefined();
    expect(lane.container.textContent).toContain(launchCopy.flowLean);
    expect(lane.state.session.brainstorm).toMatchObject({ guided_entry: 'paste', guided_pasted_rfc: RFC });

    await lane.openConfirmation();
    expect(lane.api.startRun).not.toHaveBeenCalled();
    expect(lane.container.textContent).toContain('Health endpoint');
    expect(lane.container.textContent).toContain(MESSAGES.en.budgetProfile.options.eco.label);
    await act(async () => {
      const confirm = reactProps(lane.byClass('guided-launch-bar__confirm-start')).onClick as () => void;
      confirm();
      confirm();
    });
    await lane.settle();
    expect(lane.api.startRun).toHaveBeenCalledOnce();
    expect(lane.api.startRun).toHaveBeenCalledWith({ rfc_markdown: RFC, mode: 'overnight',
      lineup: { roles: LINEUP.roles, model_overrides: {}, size: 'small' }, preset: null, launch_request_id: 'paste-key' });
    expect(lane.onLaunched).toHaveBeenCalledWith('run-42');
    expect(lane.state.session.workflow).toMatchObject({ guided_pending_launch: null, guided_lean_flow: null });
    // The pasted text is now the blueprint draft, which a later revision or replan starts from.
    expect(lane.state.session.brainstorm.latest_rfc_draft).toBe(RFC);
  });

  test('preview lineup, mode and upgrade edits stay ephemeral until launch is confirmed', async () => {
    const lane = await mountSettled(pasteSession());
    const bar = lane.renderBar.mock.lastCall?.[0];
    expect(bar).toBeDefined();
    const saves = lane.services.saveGuidedSession.mock.calls.length;
    const changedLineup = {
      ...LINEUP, roles: { ...LINEUP.roles }, customized: true,
      model_overrides: { planner: 'claude_sub:claude-opus-5-5@high' },
    };
    await act(async () => {
      bar!.onLineupChange(changedLineup);
      bar!.onModeChange('panel');
      bar!.onUpgradesApplied?.({
        lineup: { ...changedLineup, model_overrides: { planner: 'claude_sub:claude-fable-5-2@high' } },
      });
    });
    await lane.settle();
    expect(lane.services.saveGuidedSession).toHaveBeenCalledTimes(saves);
    expect(lane.services.saveLastUsedLineup).not.toHaveBeenCalled();
    expect(lane.state.session.workflow.lineup.model_overrides).toEqual({});
    await lane.openConfirmation();
    const back = findNode(lane.container, (node) => node.nodeName === 'BUTTON' && node.textContent === launchCopy.back);
    expect(back).toBeDefined();
    await clickNode(back!);
    await lane.settle();
    expect(lane.openDialog()).toBeUndefined();
    expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();
    expect(lane.services.saveGuidedSession).toHaveBeenCalledTimes(saves);
    expect(lane.services.saveLastUsedLineup).not.toHaveBeenCalled();
    expect(lane.api.startRun).not.toHaveBeenCalled();
    await lane.openConfirmation();
    await lane.confirm();
    expect(lane.api.startRun).toHaveBeenCalledOnce();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({
      mode: 'panel',
      lineup: expect.objectContaining({ model_overrides: { planner: 'claude_sub:claude-fable-5-2@high' } }),
    }));
    expect(lane.services.saveGuidedSession.mock.calls.length).toBeGreaterThan(saves);
    expect(lane.services.saveLastUsedLineup).toHaveBeenCalledOnce();
  });

  test('a blocked launch only explains why and never opens the confirmation or starts', async () => {
    const reason = MESSAGES.en.guided.m3.readiness.noGit;
    const lane = await mountSettled(pasteSession(), {
      launchResult: { state: 'blocked', pendingCount: 1, items: [{ code: 'launch_blocked', message: reason }] },
    });
    expect(reactProps(lane.byClass('action-dock__primary'))['aria-disabled']).toBe(true);
    await lane.call('action-dock__primary', 'onClick');
    const popover = findNode(lane.doc.body as unknown as TestNode, (node) =>
      node.nodeName === 'DIV' && String(reactProps(node).className ?? '').split(' ').includes('action-dock__reason'));
    expect(popover).toBeDefined();
    expect(popover!.textContent).toContain(reason);
    expect(lane.openDialog()).toBeUndefined();
    expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();
    expect(lane.api.startRun).not.toHaveBeenCalled();
  });

  test('leaving the page closes an open confirmation and returning restores the launch action', async () => {
    const lane = await mountSettled(pasteSession());
    await lane.openConfirmation();
    await lane.rerender({ active: false });
    expect(lane.openDialog()).toBeUndefined();
    expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();
    await lane.rerender({ active: true });
    expect(lane.openDialog()).toBeUndefined();
    expect(reactProps(lane.byClass('action-dock__primary'))['data-primary']).toBe('true');
    expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();
    await lane.openConfirmation();
    expect(lane.container.textContent).toContain('Health endpoint');
    await lane.confirm();
    expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ rfc_markdown: RFC }));
    expect(lane.onLaunched).toHaveBeenCalledWith('run-42');
  });

  test.each([
    ['role_provider_not_ready', ['role_provider_not_ready']],
    ['managed lineup not_ready', ['lineup_unavailable']],
  ] as const)('shows the server hint for a %s refusal', async (_label, codes) => {
    const lane = await mountPasted();
    const entry: LaunchNotReadyEntry = {
      role: 'planner', provider: 'claude_sub', reason: 'not_authenticated',
      login_cmd: 'claude auth login', api_key_env: null,
    };
    lane.api.startRun.mockRejectedValueOnce(new ApiError(409, 'Launch selection rejected', {
      code: 'LAUNCH_PREFLIGHT', codes: [...codes], not_ready: [entry],
    }));
    await lane.launch();
    expect(lane.container.textContent).toContain(MESSAGES.en.guided.m3.launch.notReadyTitle);
    expect(lane.container.textContent).toContain('Claude Code for planner is not signed in. Run claude auth login in a terminal.');
    expect(lane.state.session.workflow.guided_pending_launch).toBeNull();
    expect(lane.state.session.brainstorm.guided_pasted_rfc).toBe(RFC);
    expect(lane.onLaunched).not.toHaveBeenCalled();
  });

  test('shows the login unverified badge for a ready tool whose sign-in is unconfirmed', async () => {
    const lane = await mountPasted({ authUnverified: ['claude_sub'] });
    expect(lane.container.textContent).toContain(MESSAGES.en.guided.setup.loginUnverified);
  });

  test('forwards fallback warnings from a successful launch', async () => {
    const lane = await mountPasted();
    const warning: RoleFallbackWarning = {
      code: 'role_fallback_only', role: 'planner', provider: 'claude_sub', fallback: 'codex_sub',
      reason: 'not_authenticated', login_cmd: 'claude auth login', api_key_env: null,
    };
    lane.api.startRun.mockResolvedValueOnce({ run_id: 'run-42', warnings: [warning] });
    await lane.launch();
    expect(lane.onLaunched).toHaveBeenCalledWith('run-42', [warning]);
  });

  test('keeps both paths, waits for a fresh recommendation and restores the lean switch after a refresh', async () => {
    const saved = pasteSession();
    saved.workflow = { ...saved.workflow, mode: 'overnight', guided_lean_flow: false, lineup: small.lineup };
    const lane = await mountSettled(saved);
    expect(lane.services.recommendBlueprint).toHaveBeenCalledOnce();
    const leanSwitch = () => findNode(lane.byClass('guided-launch-bar__flow'), (node) => node.nodeName === 'INPUT')!;
    expect(reactProps(leanSwitch()).checked).toBe(false);
    expect(lane.container.textContent).toContain(launchCopy.flowWhy.lean_flow_off);

    const rec = deferred<{ recommendation: typeof small; readiness: typeof readiness }>();
    lane.services.recommendBlueprint.mockReturnValueOnce(rec.promise);
    await lane.type(`${RFC}\nMore detail.`);
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(true);
    expect(lane.container.textContent).not.toContain(pasteCopy.recommending);
    await lane.settle();
    expect(lane.services.recommendBlueprint).toHaveBeenLastCalledWith(`${RFC}\nMore detail.`, null, true);
    expect(lane.container.textContent).toContain(pasteCopy.recommending);
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(true);
    await act(async () => rec.resolve({ recommendation: small, readiness }));
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(false);

    await lane.call('guided-brainstorm__entry-switch', 'onClick');
    expect(lane.find('guided-brainstorm__composer')).toBeDefined();
    expect(reactProps(lane.byClass('rfc-step__markdown')).value).toBe(`${RFC}\nMore detail.`);
    await lane.settle();
    expect(lane.state.session.brainstorm.guided_entry).toBe('chat');
    await lane.type(RFC);
    expect(lane.find('guided-brainstorm__composer')).toBeUndefined();
    await lane.settle(2);

    await lane.remount();
    await lane.settle(2);
    expect(reactProps(lane.byClass('rfc-step__markdown')).value).toBe(RFC);
    expect(reactProps(leanSwitch()).checked).toBe(false);
    await lane.call('action-dock__primary', 'onClick');
    expect(lane.container.textContent).toContain(launchCopy.flowWhy.lean_flow_off);
    await lane.confirm();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({ rfc_markdown: RFC, lean_flow: false }));
  });

  test('the editor shows each edit at once while the preview catches up, and an emptied preview never returns', async () => {
    const lane = await mount(pasteSession('# Old plan'));
    const preview = () => lane.find('guided-brainstorm__rfc');
    const editNow = (value: string, check: () => void) => act(async () => {
      const { onChange } = reactProps(lane.byClass('rfc-step__markdown'));
      flushSync(() => (onChange as (event: unknown) => void)({ currentTarget: { value } }));
      expect(reactProps(lane.byClass('rfc-step__markdown')).value).toBe(value);
      check();
    });
    await editNow('# New plan', () => {
      expect(preview()?.textContent).toBe('Old plan');
      expect(reactProps(preview()!)['aria-busy']).toBe(true);
    });
    expect(preview()?.textContent).toBe('New plan');
    expect(reactProps(preview()!)['aria-busy']).toBe(false);
    await lane.settle();
    expect(lane.state.session.brainstorm.guided_pasted_rfc).toBe('# New plan');
    expect(lane.services.checkRfc).toHaveBeenLastCalledWith('# New plan');
    await editNow('', () => expect(preview()).toBeUndefined());
    await editNow('# Next plan', () => expect(preview()?.textContent).toBe('Next plan'));
  });

  test('an RFC with missing sections still launches once the confirmation lists them; an empty one cannot', async () => {
    const lane = await mount(blankSession());
    lane.services.checkRfc.mockResolvedValue({
      ...readiness, score: 55, safe_for_overnight: false, missing_sections: ['constraints', 'acceptance'],
    });
    await lane.type('# Quick fix\n\n## Goals\n- Fix the typo.\n');
    await lane.settle();
    expect(lane.services.recommendBlueprint).not.toHaveBeenCalled();
    expect(lane.find('guided-launch-bar')).toBeUndefined();

    await lane.call('guided-brainstorm__review-draft', 'onClick');
    await lane.settle();
    expect(lane.services.recommendBlueprint).toHaveBeenCalledOnce();
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(false);
    await lane.call('action-dock__primary', 'onClick');
    expect(lane.container.textContent).toContain(
      'The document is missing these sections: Constraints, Acceptance Criteria. You can still start the build.');
    expect(lane.api.startRun).not.toHaveBeenCalled();
    await lane.confirm();
    expect(lane.api.startRun).toHaveBeenCalledOnce();

    await lane.type('   ');
    await lane.settle();
    expect(lane.find('guided-launch-bar')).toBeUndefined();
  });

  const readinessCopy = MESSAGES.en.guided.m3.readiness;

  test('a blocked workspace keeps the start disabled and links its reason to Workspace & tools', async () => {
    const onOpenSetup = vi.fn();
    const lane = await mountPasted({ launchBlock: readinessCopy.noGit, onOpenSetup });
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(true);
    expect(lane.container.textContent).toContain(readinessCopy.launchBlocked.replace('{reason}', readinessCopy.noGit));
    await lane.call('guided-brainstorm__open-setup', 'onClick');
    expect(onOpenSetup).toHaveBeenCalledOnce();
  });

  test('readiness is checked again right before a new launch; a blocked check saves and sends nothing', async () => {
    const checkReadiness = vi.fn(async () => false);
    const lane = await mountPasted({ checkReadiness });
    await lane.call('action-dock__primary', 'onClick');
    expect(checkReadiness).not.toHaveBeenCalled();
    await lane.confirm();
    expect(checkReadiness).toHaveBeenCalledExactlyOnceWith(small.lineup);
    expect(lane.api.startRun).not.toHaveBeenCalled();
    expect(lane.state.session.workflow.launch_request_id).toBeNull();
    expect(lane.state.session.workflow.guided_pending_launch).toBeUndefined();
    expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();

    checkReadiness.mockResolvedValueOnce(true);
    await lane.launch();
    expect(checkReadiness).toHaveBeenCalledTimes(2);
    expect(lane.api.startRun).toHaveBeenCalledOnce();
  });

  test('a saved pending launch is sent again unchanged, without a new readiness check', async () => {
    const pending = { rfc_markdown: RFC, mode: 'overnight' as const, lineup: small.lineup, preset: null, launch_request_id: 'saved-key' };
    const checkReadiness = vi.fn(async () => false);
    const lane = await mountSettled(pendingSession(pending), { checkReadiness, launchBlock: readinessCopy.noTeam });
    await lane.launch();
    expect(checkReadiness).not.toHaveBeenCalled();
    expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(pending);
  });

  test.each(['another window', 'saving', 'request ID', 'reopened', 'cleared', 'normalized', 'legacy'])(
    'keeps a concurrent launch separate from the visible editor (%s)', async scenario => {
      const pending = { rfc_markdown: RFC, mode: 'overnight', lineup: small.lineup, preset: null, launch_request_id: 'other' };
      const saved = pendingSession(pending);
      const draft = scenario === 'cleared' ? '' : scenario === 'normalized' ? '  ' + RFC.trim().replaceAll('\n', '\r\n')
        : scenario === 'legacy' ? RFC : RFC.replace('Health endpoint', 'Second draft');
      saved.brainstorm.guided_pasted_rfc = draft;
      if (scenario === 'legacy') {
        delete saved.brainstorm.guided_pasted_rfc;
        saved.brainstorm.latest_rfc_draft = RFC;
      }
      const concurrent = ['another window', 'saving', 'request ID'].includes(scenario);
      const lane = await mount(concurrent ? blankSession() : saved);
      if (concurrent) {
        await lane.paste();
        const saveGate = scenario === 'saving' ? lane.holdSave() : undefined;
        if (scenario === 'another window') lane.state.session.workflow = saved.workflow;
        await lane.type(draft);
        await lane.settle(2);
        if (scenario !== 'another window') {
          lane.state.session.workflow = saved.workflow;
          await lane.launch();
          await act(async () => saveGate?.resolve());
        }
      }
      await lane.settle(2);
      if (scenario === 'normalized' || scenario === 'legacy') {
        await lane.launch();
        expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(pending);
        return;
      }
      const editor = reactProps(lane.byClass('rfc-step__markdown'));
      expect(editor).toMatchObject({ readOnly: true, value: draft });
      expect(editor.disabled).not.toBe(true);
      expect(lane.container.textContent).toContain(launchCopy.draftConflict);
      if (lane.find('action-dock__primary')) {
        expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(true);
        await lane.call('action-dock__primary', 'onClick');
      }
      expect(!!lane.openDialog()).toBe(false);
      expect(lane.api.startRun).not.toHaveBeenCalled();
      expect(lane.state.session.workflow.guided_pending_launch).toBe(JSON.stringify(pending));
      expect(lane.state.session.brainstorm.guided_pasted_rfc).toBe(draft);
    });

  test.each(['not saved', 'saved', 'read failed', 'other draft', 'other launch'])(
    'a failed launch preparation checks the saved intent without submitting it again (%s)', async outcome => {
      const lane = await mount({ ...blankSession(), workspace });
      await lane.paste();
      const save = lane.services.saveGuidedSession.getMockImplementation()!;
      const other = JSON.stringify({ launch_request_id: 'other-key', rfc_markdown: RFC, mode: 'overnight', lineup: small.lineup });
      lane.services.saveGuidedSession.mockImplementation(async patch => {
        if (!(patch.workflow as GuidedSession['workflow'] | undefined)?.guided_pending_launch) return save(patch);
        lane.services.saveGuidedSession.mockImplementation(save);
        if (outcome === 'saved') await save(patch);
        if (outcome === 'other draft') lane.state.session.brainstorm.guided_pasted_rfc = '# Someone else';
        if (outcome === 'other launch') lane.state.session.workflow.guided_pending_launch = other;
        if (outcome === 'read failed') lane.services.getGuidedSession.mockRejectedValueOnce(new Error('offline'));
        throw new Error('save failed');
      });
      await lane.launch();
      expect(lane.api.startRun).not.toHaveBeenCalled();
      expect(lane.container.textContent).toContain(launchCopy.notSent);
      expect(lane.container.textContent).not.toContain(launchCopy.uncertain);
      const editor = () => reactProps(lane.byClass('rfc-step__markdown'));
      lane.services.saveGuidedSession.mockClear();
      if (outcome === 'read failed' || outcome.startsWith('other')) {
        expect(editor().readOnly).toBe(true);
        expect(lane.byClass('guided-brainstorm__retry').textContent).toBe(MESSAGES.en.guided.m3.session.recheck);
        await lane.call('guided-brainstorm__retry', 'onClick');
        expect(lane.services.saveGuidedSession).not.toHaveBeenCalled();
        expect(lane.api.startRun).not.toHaveBeenCalled();
        if (outcome.startsWith('other')) {
          expect(editor().readOnly).toBe(true);
          expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(true);
          if (outcome === 'other draft') expect(lane.state.session.brainstorm.guided_pasted_rfc).toBe('# Someone else');
          else expect(lane.state.session.workflow.guided_pending_launch).toBe(other);
          return;
        }
      }
      const stored = outcome === 'saved';
      expect(editor().readOnly).toBe(stored);
      const current = stored ? RFC : RFC.replace('Health endpoint', 'New plan');
      if (!stored) await lane.type(current);
      await lane.settle(2);
      await lane.remount();
      await lane.settle(2);
      expect(editor()).toMatchObject({ readOnly: stored, value: current });
      await lane.launch();
      expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
        launch_request_id: 'paste-key', rfc_markdown: current,
      }));
    });

  test('restores and edits the original RFC directly while revising a stopped run', async () => {
    const revising = stoppedSession(RFC, { run_summary: 'Failed', failed_tasks: [], last_errors: {} });
    const lane = await mountSettled(revising, { allowReplanLaunch: true });
    expect(reactProps(lane.byClass('rfc-step__markdown')).value).toBe(RFC);
    expect(lane.container.textContent).toContain(pasteCopy.editTitle.split('RFC')[0]);
    const edited = `${RFC}\n- Keep docs/ARCHITECTURE.md in allowed_paths.\n`;
    await lane.type(edited);
    await lane.settle(2);
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(false);
    await lane.launch();
    expect(lane.api.startRun).toHaveBeenCalledOnce();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({ rfc_markdown: edited }));
  });

  test('a carried draft preserves history and unsent text through two round trips until Send', async () => {
    const draft = '# Health endpoint\n\n## Goals\n- Provide a health endpoint.\n';
    const unsent = 'Keep these notes.  ';
    const carriedDraft = { text: draft, token: 'carry-1' };
    const combined = `${unsent}\n\n${draft}`;
    const saved = pasteSession(draft);
    const history: GuidedSession['brainstorm']['messages'] = [
      { role: 'user', content: 'Build a health endpoint' },
      { role: 'assistant', content: 'Who is it for?' },
    ];
    Object.assign(saved.brainstorm, { guided_input: unsent, messages: history });
    const lane = await mount(saved, { carriedDraft });
    lane.services.checkRfc.mockResolvedValue({ ...readiness, safe_for_overnight: false });
    const composer = () => reactProps(lane.byClass('guided-brainstorm__input')).value;

    await lane.call('guided-brainstorm__entry-switch', 'onClick');
    expect(composer()).toBe(combined);
    const transcript = () => lane.byClass('guided-brainstorm__transcript').childNodes.map((node) => node.textContent);
    expect(transcript()).toEqual(history.map(({ content }) => expect.stringContaining(content)));

    for (let round = 0; round < 2; round += 1) {
      await lane.call('guided-brainstorm__entry-switch', 'onClick');
      expect(lane.find('guided-brainstorm__composer')).toBeUndefined();
      expect(reactProps(lane.byClass('rfc-step__markdown')).value).toBe(draft);
      await lane.rerender({ carriedDraft: undefined });
      await lane.rerender({ carriedDraft: { ...carriedDraft } });
      await lane.call('guided-brainstorm__entry-switch', 'onClick');
      expect(composer()).toBe(combined);
      expect(transcript()).toEqual(history.map(({ content }) => expect.stringContaining(content)));
    }

    await lane.settle();
    expect(lane.state.session.brainstorm).toMatchObject({ guided_input: combined, messages: history });
    await lane.remount();
    expect(composer()).toBe(combined);
    expect(lane.api.brainstormChat).not.toHaveBeenCalled();
    expect(lane.api.startRun).not.toHaveBeenCalled();

    lane.api.brainstormChat.mockResolvedValueOnce(turnResult('Carried reply', false));
    await lane.call('guided-brainstorm__composer', 'onSubmit', { preventDefault() {} });
    await lane.settle();
    expect(lane.api.brainstormChat).toHaveBeenCalledOnce();
    expect(lane.api.brainstormChat).toHaveBeenCalledWith(expect.objectContaining({
      messages: [...history, { role: 'user', content: combined.trim() }],
    }));
  });

  test('a fresh carry token can append the same text', async () => {
    const text = 'A pasted draft';
    const lane = await mount(blankSession(), { carriedDraft: { text, token: 'carry-1' } });

    await lane.rerender({ carriedDraft: { text, token: 'carry-2' } });

    expect(reactProps(lane.byClass('guided-brainstorm__input')).value).toBe(`${text}\n\n${text}`);
    expect(lane.api.brainstormChat).not.toHaveBeenCalled();
  });

  test('assistant carry-ins append to the latest input and survive a reload without sending', async () => {
    const saved = blankSession();
    saved.brainstorm.guided_input = 'Mine';
    const lane = await mount({ ...saved, workspace } as GuidedSession);
    const carry = (text: string, generation = 1) => dispatchBlueprintCarryIn(text, { ...workspace, generation });
    await act(async () => { expect([carry('One'), carry('Two'), carry('Other', 2)]).toEqual([true, true, false]); });
    await lane.settle();
    await lane.remount();
    expect(reactProps(lane.byClass('guided-brainstorm__input')).value).toBe('Mine\n\nOne\n\nTwo');
    expect(lane.api.brainstormChat).not.toHaveBeenCalled();
    unmountAll();
    expect(carry('Late')).toBe(false);
  });

  test.each(['chat', 'paste'] as const)('a locked %s blueprint refuses assistant carry-ins during launch replay', async entry => {
    const pending = { rfc_markdown: RFC, mode: 'overnight', lineup: small.lineup, preset: null, launch_request_id: 'pending' };
    const saved = pendingSession(pending);
    saved.brainstorm.guided_entry = entry;
    saved.brainstorm.guided_input = 'Mine';
    if (entry === 'chat') {
      const turn = turnResult('Draft', true, { rfc_markdown: RFC, recommendation: small });
      Object.assign(saved.brainstorm, { messages: [{ role: 'user', content: 'Idea' }, { role: 'assistant', content: turn.reply }],
        latest_rfc_draft: RFC, guided_turn_snapshot: JSON.stringify(turn), guided_retry_error: 'Offline' });
    }
    const lane = await mountSettled({ ...saved, workspace } as GuidedSession, undefined, 1);
    await act(async () => { expect(dispatchBlueprintCarryIn('New', workspace)).toBe(false); });
    if (entry === 'chat') {
      for (const name of ['item-edit', 'option', 'option--unsure', 'retry']) {
        const control = 'guided-brainstorm__' + name;
        expect(reactProps(lane.byClass(control)).disabled).toBe(true);
        await lane.call(control, 'onClick');
      }
      expect(reactProps(lane.byClass('guided-brainstorm__input')).value).toBe('Mine');
      expect(lane.api.brainstormChat).not.toHaveBeenCalled();
    }
    await lane.settle();
    expect(lane.state.session.brainstorm.guided_input).toBe('Mine');
  });

  test('opening examples cannot fill a locked input and work again when the lock clears', async () => {
    const lane = await mount(blankSession(), { workspaceSwitchPending: true });
    const fill = async (locked: boolean) => {
      expect(reactProps(lane.byClass('guided-brainstorm__scenario')).disabled).toBe(locked);
      await lane.call('guided-brainstorm__scenario', 'onClick');
      await lane.settle();
      return reactProps(lane.byClass('guided-brainstorm__input')).value;
    };
    expect(await fill(true)).toBe('');
    await lane.rerender({ workspaceSwitchPending: false });
    const example = await fill(false);
    expect(example).toBeTruthy();
    expect(lane.state.session.brainstorm.guided_input).toBe(example);
  });

  test.each(['send', 'restart'])('assistant carry-ins follow editor availability while %s waits for a save', async action => {
    const saved = blankSession();
    saved.brainstorm.messages = [{ role: 'user', content: 'Idea' }, { role: 'assistant', content: 'How?' }];
    const lane = await mount({ ...saved, workspace } as GuidedSession);
    const saveGate = lane.holdSave();
    await lane.call('guided-brainstorm__input', 'onChange', { target: { value: 'Mine' } });
    if (action === 'send') {
      lane.api.brainstormChat.mockResolvedValueOnce(turnResult('Reply', false));
      await lane.call('guided-brainstorm__composer', 'onSubmit', { preventDefault() {} });
    } else {
      lane.services.resetGuidedSession.mockRejectedValueOnce(Error('offline'));
      await lane.call('guided-brainstorm__restart', 'onClick');
      await lane.call('guided-brainstorm__restart-confirm', 'onClick');
    }
    const carry = (accepted: boolean) => act(async () => { expect(dispatchBlueprintCarryIn('New', workspace)).toBe(accepted); });
    await carry(action === 'send');
    await act(async () => saveGate.resolve());
    if (action === 'restart') await carry(true);
    await lane.settle();
    expect(lane.state.session.brainstorm.guided_input).toBe(action === 'send' ? 'New' : 'Mine\n\nNew');
  });

  test('the shared paste action carries the draft locally when the host has no callback', async () => {
    const renderPaste = vi.spyOn(rfcStepModule, 'RfcStep');
    const draft = 'Build a health endpoint.';
    const hints = [{ command: 'python -m unittest', source: 'pyproject.toml' }];
    const saved = pasteSession(draft);
    saved.brainstorm.guided_input = 'Keep these notes.';
    saved.brainstorm.messages = [{ role: 'assistant', content: 'Who is it for?' }];
    const lane = await mount(saved, { hints });
    lane.services.checkRfc.mockResolvedValue({ ...readiness, safe_for_overnight: false });

    for (let round = 0; round < 3; round += 1) {
      await lane.settle();
      const props: (Parameters<typeof rfcStepModule.RfcStep>[0]
        & Pick<GuidedBrainstormStepProps, 'hints' | 'onCarryDraft'>) | undefined = renderPaste.mock.lastCall?.[0];
      expect(props).toMatchObject({ hints, locale: 'en' });
      const carry = props?.onCarryDraft;
      if (!carry) throw new Error('Expected the paste lane to accept a carry action');
      await act(async () => carry(draft));
      expect(reactProps(lane.byClass('guided-brainstorm__input')).value).toBe(`Keep these notes.\n\n${draft}`);
      expect(lane.byClass('guided-brainstorm__transcript').textContent).toContain('Who is it for?');
      if (round < 2) await lane.call('guided-brainstorm__entry-switch', 'onClick');
    }
    expect(lane.api.brainstormChat).not.toHaveBeenCalled();
    expect(lane.api.startRun).not.toHaveBeenCalled();
  });

  test('passes the default-config flag straight to the launch bar', async () => {
    const lane = await mountSettled(pasteSession(), { configIsDefault: true }, 1);
    expect(lane.renderBar.mock.lastCall?.[0].configIsDefault).toBe(true);
    await lane.rerender({ configIsDefault: false });
    await lane.settle();
    expect(lane.renderBar.mock.lastCall?.[0].configIsDefault).toBe(false);
  });

  test('includes scenes in launchRequest only when non-empty and not a revision launch, and passes sceneModeOn from actual request', async () => {
    const emptyScenes = {
      backend_core: { review: [], execute: [] }, backend_bulk: { review: [], execute: [] },
      frontend_core: { review: [], execute: [] }, frontend_bulk: { review: [], execute: [] },
      copy_core: { review: [], execute: [] }, copy_bulk: { review: [], execute: [] },
    };
    const activeScenes = {
      ...emptyScenes,
      frontend_core: { review: ['claude_sub:claude-fable-5-2@high'], execute: ['claude_sub:claude-opus-5-5@high'] },
    };

    const withoutScenes = launchRequest(RFC, small.lineup!, 'overnight', null, true, small);
    expect('scenes' in withoutScenes).toBe(false);
    const withEmptyScenes = launchRequest(RFC, small.lineup!, 'overnight', null, true, small, null, undefined, emptyScenes);
    expect('scenes' in withEmptyScenes).toBe(false);
    const withActiveScenes = launchRequest(RFC, small.lineup!, 'overnight', null, true, small, null, undefined, activeScenes);
    expect(withActiveScenes.scenes).toEqual(activeScenes);

    const lane = await mountSettled(pasteSession(), { sceneTable: activeScenes }, 1);
    expect(lane.renderBar.mock.lastCall?.[0].sceneModeOn).toBe(true);

    await lane.rerender({ sceneTable: null });
    await lane.settle();
    expect(lane.renderBar.mock.lastCall?.[0].sceneModeOn).toBe(false);

    // Revision launch (has replan parent + allowReplanLaunch) never includes scenes
    const revSession = stoppedSession('', { run_summary: 'stopped' });
    Object.assign(revSession.brainstorm, { guided_entry: 'paste', guided_pasted_rfc: RFC });
    unmountAll();
    lane.renderBar.mockClear();
    const revLane = await mountSettled(revSession, { allowReplanLaunch: true, sceneTable: activeScenes }, 1);
    expect(revLane.renderBar.mock.lastCall?.[0].sceneModeOn).toBe(false);
  });

  test('the pause switch starts off on every visit, is not kept in the session, and sends pause_after_plan only when on', async () => {
    const pauseSwitch = (lane: { byClass(name: string): TestNode }) =>
      findNode(lane.byClass('guided-launch-bar__pause'), (node) => node.nodeName === 'INPUT')!;

    const off = await mountPasted();
    expect(reactProps(pauseSwitch(off)).checked).toBe(false);
    await off.launch();
    expect(off.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.not.objectContaining({ pause_after_plan: expect.anything() }));

    const lane = await mountPasted();
    await tick(pauseSwitch(lane), true);
    expect(reactProps(pauseSwitch(lane)).checked).toBe(true);
    await lane.settle();
    expect(JSON.stringify(lane.state.session)).not.toContain('pause');
    // Leaving the launch step and coming back starts with the switch off again.
    await lane.remount();
    await lane.settle(2);
    expect(reactProps(pauseSwitch(lane)).checked).toBe(false);
    await tick(pauseSwitch(lane), true);
    await lane.call('action-dock__primary', 'onClick');
    expect(reactProps(pauseSwitch(lane)).checked).toBe(true);
    await lane.confirm();
    expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ rfc_markdown: RFC, pause_after_plan: true }));
  });

  test('a revision launch shows no pause switch and sends no pause_after_plan', async () => {
    const revising = stoppedSession(RFC, { run_summary: 'Failed', failed_tasks: [], last_errors: {} });
    const lane = await mountSettled(revising, { allowReplanLaunch: true });
    expect(lane.renderBar.mock.lastCall?.[0].pauseAfterPlan).toBeNull();
    expect(lane.find('guided-launch-bar__pause')).toBeUndefined();
    await lane.launch();
    expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.not.objectContaining({ pause_after_plan: expect.anything() }));
  });

  describe('repair escalation on the confirmation', () => {
    const repairCopy = REPAIR_COPY.en;
    const team = small.lineup;
    const start = { role: 'planner', provider: 'claude_sub', model: 'opus-x', effort: 'medium', speed: '' } as const;

    function snapshotFor(allow: boolean, highest: 'high' | 'xhigh' = 'high', version = 1): RepairSnapshot {
      const plan = (slots: RepairSnapshot['plans'][string]['slots']) => ({ slots, version, generated_at: 'now', authorization: {
        workspace: '/repo', seats: [], allow_repair_effort_step_up: allow, escalate_role: '', lineup_digest: 'l',
        scenes_digest: 's', exclusions: [] } });
      return { version, workspace: { path: '/repo', generation: 1 }, allow_repair_effort_step_up: allow,
        lineup_digest: 'l', scenes_digest: 's', plans: {
          'task:critical_executor': plan([{ start, takeovers: [], fallbacks: [{ ...start, provider: 'claude_api' }],
            upgrades: allow ? [{ target: { ...start, effort: highest }, role_takeover: false, capability_upgrade: true,
              availability_fallback: false }] : [],
            highest_effort: allow ? highest : 'medium', restriction: '', unavailable_reason: '', verified_capability: true }]),
          'milestone:': plan([{ start: { ...start, model: 'sonnet-x', effort: '' }, upgrades: [], fallbacks: [],
            takeovers: [{ target: { ...start, role: 'critical_executor', model: 'gpt-y', effort: 'high' }, role_takeover: true,
              capability_upgrade: false, availability_fallback: false }],
            highest_effort: '', restriction: 'locked', unavailable_reason: '', verified_capability: true }]),
        } };
    }

    function repairApi(preview: RepairPreviewFetch) {
      return { brainstormChat: vi.fn(), previewRepair: vi.fn(preview),
        startRun: vi.fn(async (_payload: unknown): Promise<{ run_id: string }> => ({ run_id: 'run-42' })) };
    }

    type Lane = Awaited<ReturnType<typeof mount>>;
    const repairSwitch = (lane: Lane) => findNode(lane.byClass('guided-launch-bar__repair'), (node) => node.nodeName === 'INPUT')!;
    const repairText = (lane: Lane) => lane.byClass('guided-launch-bar__repair').textContent;
    const status = (lane: Lane) => reactProps(lane.byClass('guided-launch-bar__repair'))['data-repair-status'];
    const confirmDisabled = (lane: Lane) => reactProps(lane.byClass('guided-launch-bar__confirm-start')).disabled;
    async function open(api: ReturnType<typeof repairApi>) {
      const lane = await mountPasted({ api });
      await lane.call('action-dock__primary', 'onClick');
      await lane.settle();
      return lane;
    }

    test('starts off, shows the server path, and sends the snapshot the user saw without changing the team', async () => {
      const api = repairApi(async (body) => ({ repair_snapshot: snapshotFor(body.allow_repair_effort_step_up === true) }));
      const lane = await open(api);
      expect(api.previewRepair).toHaveBeenCalledExactlyOnceWith({ lineup: team, allow_repair_effort_step_up: false },
        expect.any(AbortSignal));
      expect(reactProps(repairSwitch(lane)).checked).toBe(false);
      expect(status(lane)).toBe('ready');
      for (const shown of [repairCopy.stepUpOff, repairCopy.restrictions.locked, `${repairCopy.handTo} `, repairCopy.milestone,
        'opus-x Medium', 'gpt-y High']) expect(repairText(lane)).toContain(shown);

      const workflow = structuredClone(lane.state.session.workflow);
      const saves = lane.services.saveGuidedSession.mock.calls.length;
      await tick(repairSwitch(lane), true);
      await lane.settle();
      expect(api.previewRepair).toHaveBeenLastCalledWith({ lineup: team, allow_repair_effort_step_up: true }, expect.any(AbortSignal));
      expect(repairText(lane)).toContain('opus-x Medium → opus-x High');
      // Ticking the switch is not a team or project preference.
      expect(lane.services.saveGuidedSession).toHaveBeenCalledTimes(saves);
      expect(lane.state.session.workflow).toEqual(workflow);

      await lane.confirm();
      expect(api.startRun).toHaveBeenCalledExactlyOnceWith({ rfc_markdown: RFC, mode: 'overnight', lineup: team, preset: null,
        launch_request_id: 'paste-key', allow_repair_effort_step_up: true, repair_snapshot: snapshotFor(true) });
      const persisted = lane.services.saveGuidedSession.mock.calls
        .map(([patch]) => (patch.workflow as Record<string, unknown> | undefined)?.guided_pending_launch)
        .find((value) => typeof value === 'string');
      expect(JSON.parse(persisted as string)).toMatchObject({ launch_request_id: 'paste-key', allow_repair_effort_step_up: true,
        repair_snapshot: snapshotFor(true) });
      expect(lane.services.saveLastUsedLineup).toHaveBeenCalledOnce();
      expect(JSON.stringify(lane.services.saveLastUsedLineup.mock.calls)).not.toContain('repair');
    });

    test('late and stale previews are dropped; a failed preview blocks only the switched-on launch', async () => {
      const calls: { body: RepairPreviewRequest; signal: AbortSignal; resolve(value: { repair_snapshot: RepairSnapshot }): void;
        reject(error: unknown): void }[] = [];
      const api = repairApi((body, signal) => new Promise((resolve, reject) => { calls.push({ body, signal, resolve, reject }); }));
      const lane = await open(api);
      await tick(repairSwitch(lane), true);
      expect(calls.map((call) => call.body.allow_repair_effort_step_up)).toEqual([false, true]);
      expect(calls[0].signal.aborted).toBe(true);
      expect(status(lane)).toBe('loading');
      expect(confirmDisabled(lane)).toBe(true);
      await act(async () => calls[1].resolve({ repair_snapshot: snapshotFor(true) }));
      await act(async () => calls[0].resolve({ repair_snapshot: snapshotFor(false) }));
      expect(status(lane)).toBe('ready');
      expect(repairText(lane)).toContain('opus-x Medium → opus-x High');
      expect(repairText(lane)).not.toContain(repairCopy.stepUpOff);
      expect(reactProps(repairSwitch(lane)).checked).toBe(true);
      expect(confirmDisabled(lane)).toBe(false);

      // A replaced model makes the shown authorization stale before it can be sent.
      const nextTeam = { ...team, model_overrides: { planner: 'opus-z@high' } };
      await lane.rerender({});
      await act(async () => lane.renderBar.mock.lastCall![0].onUpgradesApplied!({ lineup: nextTeam }));
      expect(calls[2].body).toEqual({ lineup: expect.objectContaining({ model_overrides: nextTeam.model_overrides }),
        allow_repair_effort_step_up: true });
      expect(status(lane)).toBe('loading');
      expect(confirmDisabled(lane)).toBe(true);
      await act(async () => calls[2].reject(new ApiError(500, 'offline')));
      expect(status(lane)).toBe('failed');
      expect(repairText(lane)).toContain(repairCopy.failed);
      expect(confirmDisabled(lane)).toBe(true);
      await lane.confirm();
      expect(api.startRun).not.toHaveBeenCalled();

      // Turning the switch off continues on the current team even when the preview fails again.
      await tick(repairSwitch(lane), false);
      await act(async () => calls[3].reject(new ApiError(500, 'offline')));
      expect(repairText(lane)).toContain(repairCopy.failedOff);
      expect(confirmDisabled(lane)).toBe(false);
      await lane.confirm();
      expect(api.startRun).toHaveBeenCalledOnce();
      const [sent] = api.startRun.mock.calls[0];
      expect(sent).toMatchObject({ launch_request_id: 'paste-key', lineup: { model_overrides: nextTeam.model_overrides } });
      expect(sent).not.toHaveProperty('repair_snapshot');
      expect(sent).not.toHaveProperty('allow_repair_effort_step_up');
    });

    test('a 409 REPAIR_PLAN_CHANGED drops the stale authorization and needs a fresh confirmation', async () => {
      let server = snapshotFor(true);
      const api = repairApi(async () => ({ repair_snapshot: server }));
      api.startRun.mockImplementationOnce(async () => {
        server = snapshotFor(true, 'xhigh', 2);
        throw new RepairPlanChangedError({ code: 'REPAIR_PLAN_CHANGED', repair_snapshot: server });
      });
      const lane = await open(api);
      await tick(repairSwitch(lane), true);
      await lane.settle();
      await lane.confirm();
      expect(api.startRun).toHaveBeenCalledOnce();
      expect(lane.onLaunched).not.toHaveBeenCalled();
      expect(lane.state.session.workflow).toMatchObject({ guided_pending_launch: null, launch_request_id: null });
      expect(repairText(lane)).toContain(repairCopy.changed);
      expect(repairText(lane)).toContain('opus-x Medium → opus-x XHigh');
      expect(reactProps(repairSwitch(lane)).checked).toBe(true);

      await lane.confirm();
      expect(api.startRun).toHaveBeenCalledTimes(2);
      expect(api.startRun).toHaveBeenLastCalledWith(expect.objectContaining({ allow_repair_effort_step_up: true,
        repair_snapshot: snapshotFor(true, 'xhigh', 2) }));
      expect(lane.onLaunched).toHaveBeenCalledWith('run-42');
    });

    test('a replay after an uncertain start shows the saved choice and sends it unchanged without a new preview', async () => {
      const pending = { rfc_markdown: RFC, mode: 'overnight' as const, lineup: team, preset: null, launch_request_id: 'saved-key',
        allow_repair_effort_step_up: true, repair_snapshot: snapshotFor(true) };
      const api = repairApi(async () => ({ repair_snapshot: snapshotFor(false) }));
      api.startRun.mockRejectedValueOnce(new ApiError(0, 'timed out'));
      const lane = await mountSettled(pendingSession(pending), { api });
      await lane.call('action-dock__primary', 'onClick');
      expect(status(lane)).toBe('saved');
      expect(reactProps(repairSwitch(lane))).toMatchObject({ checked: true, disabled: true });
      expect(repairText(lane)).toContain('opus-x Medium → opus-x High');
      for (let attempt = 0; attempt < 2; attempt += 1) {
        await lane.confirm();
      }
      expect(api.startRun.mock.calls).toEqual([[pending], [pending]]);
      expect(api.previewRepair).not.toHaveBeenCalled();
    });
  });
});

/*
 * Work record 20261126-182700-m3-t3 (PST), branch baton/e33e97/m3-t3, base f3852b5.
 * Scope: the M3-T3 file whitelist. Added the session-backed brainstorm model,
 * protected retry, recommendation and lineup drawer, and keyed single-flight
 * launch. The whitelist excludes LOG.md and LOG-INDEX.md, so this record stays
 * with the regression test. No commit was created; base f3852b5 is the rollback
 * reference for the originally clean worktree.
 * Verification: 84 targeted tests and all 850 web tests passed with
 * --configLoader runner; TypeScript typecheck and production build passed.
 * The exact requested command failed at startup with EPERM writing the shared
 * node_modules/.vite-temp junction. Browser automation required an unavailable
 * approval; real-browser and user acceptance remain unverified.
 * Stop & replan preserves the revision but its launch is disabled: startRun
 * cannot attach a parent. Sign-Off currently creates a child directly without
 * entering Blueprint. Both require parent/backend work outside this whitelist.
 * Status: partially self-tested; integration blocked, pending user acceptance.
 */
