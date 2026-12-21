import { act, createElement } from 'react';
import { createRoot } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { ApiError, type BlueprintCard, type BrainstormTurnResult, type ChecklistItem, type GuidedSession,
  type BatonApiClient, type LaunchNotReadyEntry, type ProposeBindingsResponse, type RecommendedLineup,
  RepairPlanChangedError, type RepairPreviewRequest, type RepairSnapshot, type RoleFallbackWarning } from '../../api/client';
import { MESSAGES } from '../../i18n/messages';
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
    title: 'Todo app',
    summary: 'A small todo app.',
    deliverables: ['web/index.html'],
    touched_areas: ['web/'],
    verification_plan: ['npm test'],
    readiness_score: score,
    ready_to_launch: ready,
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
    calls,
    brainstormChat: vi.fn(async () => {
      calls.push('chat');
      return queue.shift()!;
    }),
    startRun: vi.fn(async (): Promise<{ run_id: string; warnings?: RoleFallbackWarning[] }> => {
      calls.push('start');
      return { run_id: 'run-42' };
    }),
  } satisfies GuidedBrainstormApi & { calls: string[] };
}

function memoryStorage(initial: Record<string, string> = {}) {
  const data = new Map(Object.entries(initial));
  return {
    data,
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => void data.set(key, value),
    removeItem: (key: string) => void data.delete(key),
  };
}

const brokenStorage = {
  getItem: () => { throw new Error('blocked'); },
  setItem: () => { throw new Error('full'); },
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
  });

  test('Enter sends, Shift+Enter and IME composition do not', () => {
    expect(shouldSubmitOnKey({ key: 'Enter', shiftKey: false })).toBe(true);
    expect(shouldSubmitOnKey({ key: 'Enter', shiftKey: true })).toBe(false);
    expect(shouldSubmitOnKey({ key: 'Enter', shiftKey: false, isComposing: true })).toBe(false);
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
    let finish!: (value: string) => void;
    const launch = vi.fn(() => new Promise<string>((resolve) => { finish = resolve; }));
    const first = flight(launch);
    const second = flight(launch);
    expect(launch).toHaveBeenCalledTimes(1);
    finish('run-id');
    await expect(first).resolves.toBe('run-id');
    await expect(second).resolves.toBe('run-id');
  });

  test('persists one request ID and exact payload before two rapid clicks dispatch one start call', async () => {
    const session: GuidedSession = {
      schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: 'old-run',
      brainstorm: { messages: [], checklist: [], latest_rfc_draft: '# draft', selected_l0_model: null, has_online_draft: true },
      workflow: { mode: 'overnight', lineup: { roles: LINEUP.roles, model_overrides: {} }, preset: null,
        panel_enabled: false, launch_request_id: 'old-key' }, open_human_gate: null, open_drawer: null,
    };
    const calls: string[] = [];
    let resolve!: (value: { run_id: string }) => void;
    const startRun = vi.fn((_payload: Parameters<GuidedBrainstormApi['startRun']>[0]) => {
      calls.push('start'); return new Promise<{ run_id: string }>((done) => { resolve = done; });
    });
    const persistence = {
      save: vi.fn(() => { calls.push('save'); }),
      flush: vi.fn(async () => { calls.push('flush'); return session; }),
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
    expect(persistence.save).toHaveBeenCalledWith({ workflow: { launch_request_id: null, guided_launch_parent: 'old-run' } });
    expect(calls.indexOf('flush')).toBeLessThan(calls.indexOf('start'));
    expect(startRun).toHaveBeenCalledWith(expect.objectContaining({ launch_request_id: 'new-stable-key', rfc_markdown: '# revised' }));
    expect(onPrepared).toHaveBeenCalledWith(startRun.mock.calls[0][0]);
    resolve({ run_id: 'new-run' });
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
    const session: GuidedSession = {
      schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: 'run-1',
      brainstorm: { messages: [], checklist: [], latest_rfc_draft: '# prior', selected_l0_model: null, has_online_draft: true,
        replan_contexts: { 'run-1': JSON.stringify({ run_summary: 'Build failed',
          failed_tasks: [{ id: 'T1', title: 'Tests' }], last_errors: { T1: 'pytest failed' } }) } },
      workflow: { mode: 'overnight', preset: null, panel_enabled: false, launch_request_id: null,
        lineup: { roles: LINEUP.roles, model_overrides: {}, size: 'medium' } },
      open_human_gate: null, open_drawer: null,
    };
    expect(brainstormRequestContext(session, '# prior', 'Fix the tests', null, 'codex:strong@high')).toEqual({
      requested_l0_model: 'codex:strong@high',
      revision_context: { prior_rfc: '# prior', requested_changes: 'Fix the tests' },
      failure_context: 'Build failed\nT1 — Tests\nT1: pytest failed',
      previous_lineup: session.workflow.lineup,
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
    scenario: 'web_app',
    turn: turnResult('Who is it for?', false),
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
    expect(api.brainstormChat).toHaveBeenLastCalledWith({
      messages: [history[0]], scenario: 'web_app', locale: 'en',
    });
    expect(result.messages).toEqual([history[0], { role: 'assistant', content: 'Live reply.' }]);
    await expect(retryBrainstormTurn(api, [], null)).rejects.toThrow();
  });

  test('the lineup L0 model choice is sent with each turn', async () => {
    const api = fakeApi([turnResult('ok', false), turnResult('ok', false)]);
    const lineup: RecommendedLineup = {
      ...LINEUP,
      roles: { brainstorm_and_final_gate: 'codex_sub', bulk_worker: 'dsh_opencode' },
      model_overrides: { brainstorm_and_final_gate: 'codex_sub:gpt-6.2-astra@xhigh', bulk_worker: 'dsh_opencode:x@max' },
    };
    await sendBrainstormTurn(api, [], 'Add CSV export', null, 'en', lineup);
    expect(api.brainstormChat).toHaveBeenLastCalledWith({
      messages: [{ role: 'user', content: 'Add CSV export' }],
      scenario: null,
      locale: 'en',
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
      createElement(BrainstormTurn, {
        message: { role: 'user', content: '**keep raw**' },
      }),
    );
    expect(userMarkup).toContain('**keep raw**');
    expect(userMarkup).not.toContain('<strong>');
  });
});

// The project runs Vitest in Node; this small host supports mounting the real
// component and invoking its handlers without adding a DOM dependency.
class TestNode {
  childNodes: TestNode[] = [];
  parentNode: TestNode | null = null;
  nodeValue: string | null = null;
  constructor(public nodeType: number, public nodeName: string, public ownerDocument: TestDocument) {}
  appendChild(node: TestNode) { node.parentNode?.removeChild(node); this.childNodes.push(node); node.parentNode = this; return node; }
  removeChild(node: TestNode) { this.childNodes.splice(this.childNodes.indexOf(node), 1); node.parentNode = null; return node; }
  insertBefore(node: TestNode, before: TestNode) {
    node.parentNode?.removeChild(node); this.childNodes.splice(this.childNodes.indexOf(before), 0, node); node.parentNode = this; return node;
  }
  get firstChild() { return this.childNodes[0] ?? null; }
  get textContent(): string { return this.nodeValue ?? this.childNodes.map((child) => child.textContent).join(''); }
  set textContent(value: string) {
    this.childNodes = [];
    this.nodeValue = this.nodeType === 3 ? value : null;
    if (this.nodeType !== 3 && value) this.appendChild(this.ownerDocument.createTextNode(value));
  }
  addEventListener() {}
  removeEventListener() {}
}

class TestElement extends TestNode {
  tagName: string;
  namespaceURI = 'http://www.w3.org/1999/xhtml';
  style: Record<string, string> = {};
  attributes: Record<string, string> = {};
  value = '';
  checked = false;
  selected = false;
  disabled = false;
  multiple = false;
  constructor(tag: string, document: TestDocument) { super(1, tag.toUpperCase(), document); this.tagName = this.nodeName; }
  setAttribute(name: string, value: string) { this.attributes[name] = String(value); }
  removeAttribute(name: string) { delete this.attributes[name]; }
  setAttributeNS(_namespace: string, name: string, value: string) { this.setAttribute(name, value); }
  get options(): TestElement[] {
    return this.childNodes.flatMap((child) => child instanceof TestElement
      ? child.tagName === 'OPTION' ? [child] : child.options : []);
  }
  focus() { this.ownerDocument.activeElement = this; }
  open = false;
  showModal() { this.open = true; }
  close() { this.open = false; }
}

class TestDocument {
  nodeType = 9;
  documentElement = new TestElement('html', this);
  body = new TestElement('body', this);
  activeElement: TestElement | null = this.body;
  createElement(tag: string) { return new TestElement(tag, this); }
  createElementNS(_namespace: string, tag: string) { return this.createElement(tag); }
  createTextNode(value: string) { const node = new TestNode(3, '#text', this); node.nodeValue = value; return node; }
  addEventListener() {}
  removeEventListener() {}
}

function reactProps(node: TestNode): Record<string, unknown> {
  const key = Object.keys(node).find((name) => name.startsWith('__reactProps$'));
  return key ? (node as unknown as Record<string, Record<string, unknown>>)[key] : {};
}

function findNode(root: TestNode, predicate: (node: TestNode, props: Record<string, unknown>) => boolean): TestNode | undefined {
  if (predicate(root, reactProps(root))) return root;
  for (const child of root.childNodes) {
    const found = findNode(child, predicate);
    if (found) return found;
  }
  return undefined;
}

afterEach(() => vi.unstubAllGlobals());

test('mounted step preserves, restores, launches once, and replans with failure context', async () => {
  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', { document, HTMLIFrameElement: class {}, matchMedia: () => ({ matches: true }),
    addEventListener() {}, removeEventListener() {}, localStorage: memoryStorage() });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('crypto', { randomUUID: () => 'one-launch-id' });
  let session: GuidedSession = {
    schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
    workflow: { mode: null, lineup: { roles: {}, model_overrides: {} }, preset: null, panel_enabled: false, launch_request_id: null },
    open_human_gate: null, open_drawer: null,
  };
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
    session = { ...session, brainstorm: { ...session.brainstorm,
      messages: [...request.messages, { role: 'assistant', content: result.reply }],
      checklist: result.guide.checklist, latest_rfc_draft: result.rfc_markdown, has_online_draft: true } };
    return result;
  }) };
  const services = {
    getGuidedSession: vi.fn(async () => structuredClone(session)),
    saveGuidedSession: vi.fn(async (patch: Partial<GuidedSession>) => {
      session = { ...session, ...patch,
        brainstorm: { ...session.brainstorm, ...patch.brainstorm },
        workflow: { ...session.workflow, ...patch.workflow,
          lineup: { ...session.workflow.lineup, ...patch.workflow?.lineup } } };
      return structuredClone(session);
    }),
    resetGuidedSession: vi.fn(async () => session),
    getL0Models: vi.fn(async () => ({ models: [
      { provider: 'one', model: 'first', effort: 'high', spec: 'one:first@high', label: 'First' },
      { provider: 'two', model: 'second', effort: 'high', spec: 'two:second@high', label: 'Second' },
    ], auto_selected: 'one:first@high' })),
    getModelCatalog: vi.fn(async () => ({ ...BUILTIN_MODEL_CATALOG, cache: {} })),
    getLineupProfiles: vi.fn(async () => ({ profiles: [], last_used: null })),
    saveLineupProfile: vi.fn(),
    deleteLineupProfile: vi.fn(),
    saveLastUsedLineup: vi.fn(async () => ({ profiles: [], last_used: null })),
    getRolesConfig: vi.fn(async () => ({ budget_profile: 'balanced' })),
  };
  const container = document.createElement('div');
  let root = createRoot(container as unknown as HTMLElement);
  const onLaunched = vi.fn();
  const element = () => createElement(GuidedBrainstormStep, {
    locale: 'en', lineup: LINEUP, onLaunched, api, projectPath: '/repo', services: services as never,
  });
  await act(async () => root.render(element()));
  const byClass = (name: string) => findNode(container, (_node, props) =>
    typeof props.className === 'string' && props.className.split(' ').includes(name))!;
  const change = async (value: string) => act(async () => {
    const handler = reactProps(byClass('guided-brainstorm__input')).onChange as (event: unknown) => void;
    handler({ target: { value }, currentTarget: { value } });
  });
  const submit = async () => act(async () => {
    const handler = reactProps(byClass('guided-brainstorm__composer')).onSubmit as (event: unknown) => void;
    handler({ preventDefault() {} });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  await change('Build it');
  await submit();
  expect(container.textContent).toContain('Todo app');
  expect(container.textContent).toContain('first-model');
  await act(async () => {
    const trigger = byClass('l0-model-switcher__select');
    (reactProps(trigger).onClick as () => void)();
  });
  await act(async () => {
    const option = findNode(document.body as unknown as TestNode, (_node, props) =>
      props['data-model-picker-option'] === 'two:second@high');
    expect(option).toBeDefined();
    (reactProps(option!).onClick as () => void)();
  });
  await change('Change it');
  await submit();
  expect(container.textContent).toContain('Todo app');
  expect(container.textContent).not.toContain('Incorrect replacement');
  expect(container.textContent).toContain('Try again');
  await act(async () => {
    (reactProps(byClass('guided-brainstorm__retry')).onClick as () => void)();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(api.brainstormChat).toHaveBeenLastCalledWith(expect.objectContaining({ requested_l0_model: 'two:second@high' }));
  expect(container.textContent).toContain('second-model');
  expect(container.textContent).toContain('Recommended plan');
  await vi.waitFor(() => expect(session.brainstorm.guided_turn_snapshot).toBeTruthy());
  await act(async () => root.unmount());
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => root.render(element()));
  expect(container.textContent).toContain('Todo app');
  expect(container.textContent).toContain('second-model');
  expect(byClass('l0-model-switcher__select').textContent).toContain('Second');
  expect(container.textContent).toContain('Recommended plan');
  // The recommendation card sits under the chat, not in the narrow blueprint sidebar.
  let cardParent = byClass('guided-launch-bar').parentNode;
  while (cardParent && !String(reactProps(cardParent).className ?? '').startsWith('guided-brainstorm__')) {
    cardParent = cardParent.parentNode;
  }
  expect(reactProps(cardParent!).className).toBe('guided-brainstorm__chat');

  await act(async () => {
    const toggle = findNode(container, (node, props) => node.nodeName === 'INPUT'
      && props.type === 'checkbox' && props.checked === false && props.role === 'switch')!;
    (reactProps(toggle).onChange as (event: unknown) => void)({ currentTarget: { checked: true } });
  });
  api.startRun.mockRejectedValueOnce(new ApiError(409, 'Panel unavailable', { code: 'LAUNCH_PREFLIGHT',
    codes: ['synthesizer_credentials_missing'], fallback: { ...recommendation, size: 'large', fallback: true,
      reason_code: 'synthesizer_credentials_missing', explanation_codes: ['synthesizer_credentials_missing'] } }));
  await act(async () => { (reactProps(byClass('action-dock__primary')).onClick as () => void)(); });
  expect(api.startRun).not.toHaveBeenCalled();
  await act(async () => {
    (reactProps(byClass('guided-launch-bar__confirm-start')).onClick as () => void)();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(container.textContent).toContain(MESSAGES.en.guided.m3.recommendation.reasons.synthesizer_credentials_missing);
  expect(findNode(container, (node, props) => node.nodeName === 'INPUT' && props.type === 'checkbox'
    && props.disabled === true && typeof props['aria-describedby'] === 'string')).toBeDefined();
  api.startRun.mockClear();
  let finish!: (value: { run_id: string }) => void;
  api.startRun.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
  await act(async () => { (reactProps(byClass('action-dock__primary')).onClick as () => void)(); });
  await act(async () => {
    const click = reactProps(byClass('guided-launch-bar__confirm-start')).onClick as () => void;
    click();
    click();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(api.startRun).toHaveBeenCalledOnce();
  expect(api.startRun).toHaveBeenCalledWith(expect.objectContaining({ launch_request_id: 'one-launch-id' }));
  expect(reactProps(byClass('guided-launch-bar__confirm-start')).disabled).toBe(true);
  await act(async () => { finish({ run_id: 'run-42' }); });
  expect(onLaunched).toHaveBeenCalledOnce();
  await act(async () => root.unmount());

  session = { ...session, active_run_id: 'run-42', active_stage: 'blueprint',
    brainstorm: { ...session.brainstorm, replan_contexts: { 'run-42': JSON.stringify({
      run_summary: 'Build failed', failed_tasks: [{ id: 'T1', title: 'Tests' }], last_errors: { T1: 'pytest failed' },
    }) } }, workflow: { ...session.workflow, mode: 'overnight', lineup: { ...session.workflow.lineup, size: 'medium' } } };
  results.push(turnResult('Revised blueprint', true, { ...first, reply: 'Revised blueprint', responding_model: 'second-model',
    recommendation: { ...recommendation, mode: 'panel', size: 'large', size_changed: true,
      explanation_codes: ['previous_lineup_preserved'] } }));
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => root.render(element()));
  const countClear = (node: TestNode): number => {
    const classes = reactProps(node).className;
    return (typeof classes === 'string' && classes.includes('guided-brainstorm__item--clear') ? 1 : 0)
      + node.childNodes.reduce((total, child) => total + countClear(child), 0);
  };
  expect(countClear(container)).toBe(5);
  expect(container.textContent).toContain('Todo app');
  expect(findNode(container, (_node, props) => props.className === 'guided-launch-bar')).toBeUndefined();
  await change('Fix the tests');
  await submit();
  expect(api.brainstormChat).toHaveBeenLastCalledWith(expect.objectContaining({
    revision_context: { prior_rfc: first.rfc_markdown, requested_changes: 'Fix the tests' },
    failure_context: 'Build failed\nT1 — Tests\nT1: pytest failed',
    previous_lineup: expect.objectContaining({ roles: LINEUP.roles, size: 'medium' }),
  }));
  expect(findNode(container, (_node, props) => props['data-current-size'] === 'medium')).toBeDefined();
  expect(reactProps(byClass('action-dock__primary')).disabled).toBe(true);
  expect(container.textContent).toContain('cannot attach the stopped run');
  await act(async () => root.unmount());
});

test('start over asks first and only clears the conversation after confirming', async () => {
  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', { document, HTMLIFrameElement: class {}, matchMedia: () => ({ matches: true }),
    addEventListener() {}, removeEventListener() {}, localStorage: memoryStorage() });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  let session: GuidedSession = {
    schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
    brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
    workflow: { mode: null, lineup: { roles: {}, model_overrides: {} }, preset: null, panel_enabled: false, launch_request_id: null },
    open_human_gate: null, open_drawer: null,
  };
  const api = fakeApi([turnResult('First response', false)]);
  const services = {
    getGuidedSession: vi.fn(async () => structuredClone(session)),
    saveGuidedSession: vi.fn(async (patch: Partial<GuidedSession>) => {
      session = { ...session, ...patch,
        brainstorm: { ...session.brainstorm, ...patch.brainstorm },
        workflow: { ...session.workflow, ...patch.workflow,
          lineup: { ...session.workflow.lineup, ...patch.workflow?.lineup } } };
      return structuredClone(session);
    }),
    resetGuidedSession: vi.fn(async () => session),
    getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
    getModelCatalog: vi.fn(async () => ({ ...BUILTIN_MODEL_CATALOG, cache: {} })),
    getLineupProfiles: vi.fn(async () => ({ profiles: [], last_used: null })),
    saveLineupProfile: vi.fn(),
    deleteLineupProfile: vi.fn(),
    saveLastUsedLineup: vi.fn(async () => ({ profiles: [], last_used: null })),
    getRolesConfig: vi.fn(async () => ({ budget_profile: 'balanced' })),
  };
  const copy = MESSAGES.en.guided.brainstorm;
  const container = document.createElement('div');
  const root = createRoot(container as unknown as HTMLElement);
  await act(async () => root.render(createElement(GuidedBrainstormStep, {
    locale: 'en', lineup: LINEUP, onLaunched: () => {}, api, projectPath: '/repo', services: services as never,
  })));
  const byClass = (name: string) => findNode(container, (_node, props) =>
    typeof props.className === 'string' && props.className.split(' ').includes(name));
  const click = async (name: string) => act(async () => {
    (reactProps(byClass(name)!).onClick as () => void)();
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  await act(async () => {
    (reactProps(byClass('guided-brainstorm__input')!).onChange as (event: unknown) => void)(
      { target: { value: 'Build it' }, currentTarget: { value: 'Build it' } });
  });
  await act(async () => {
    (reactProps(byClass('guided-brainstorm__composer')!).onSubmit as (event: unknown) => void)({ preventDefault() {} });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(container.textContent).toContain('First response');

  await click('guided-brainstorm__restart');
  expect(container.textContent).toContain(copy.restartConfirm);
  expect(container.textContent).toContain(copy.restartConfirmBody);
  expect(container.textContent).toContain('First response');
  await click('guided-brainstorm__restart-cancel');
  expect(byClass('guided-brainstorm__restart-confirm')).toBeUndefined();
  expect(container.textContent).toContain('First response');
  expect(services.saveGuidedSession).not.toHaveBeenCalledWith(expect.objectContaining({ brainstorm: expect.objectContaining({ messages: [] }) }));

  await click('guided-brainstorm__restart');
  await click('guided-brainstorm__restart-confirm');
  expect(byClass('guided-brainstorm__restart-confirm')).toBeUndefined();
  expect(container.textContent).not.toContain('First response');
  expect(services.saveGuidedSession).toHaveBeenCalledWith(expect.objectContaining({ brainstorm: expect.objectContaining({ messages: [] }) }));
  await act(async () => root.unmount());
});

describe('paste RFC fast lane', () => {
  const RFC = '# Health endpoint\n\n## Goals\n- Provide a health endpoint.\n\n## Constraints\n- Keep the server.\n\n'
    + '## Verification & Acceptance Criteria\n1. The tests pass.\n\n```bash\npython -m unittest\n```\n';
  const readiness: RfcReadinessResult = {
    score: 100, safe_for_overnight: true, missing_sections: [], warnings: [], detected_commands: ['python -m unittest'],
  };
  const small = { mode: 'overnight' as const, preset: null, size: 'small' as const,
    lineup: { roles: LINEUP.roles, model_overrides: {}, size: 'small' as const }, reason_code: 'small_eco',
    explanation_key: 'workflow.small_eco', fallback: false, size_changed: null, explanation_codes: ['size_estimated', 'small_eco'],
    substitutions: [], flow: 'lean' as const, flow_reason: 'small_rfc_has_verification' };
  const launchCopy = MESSAGES.en.guided.m3.launch;
  const pasteCopy = MESSAGES.en.guided.pasteRfc;

  function blankSession(): GuidedSession {
    return {
      schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
      brainstorm: { messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false },
      workflow: { mode: null, lineup: { roles: {}, model_overrides: {} }, preset: null, panel_enabled: false, launch_request_id: null },
      open_human_gate: null, open_drawer: null,
    };
  }

  async function mount(initial: GuidedSession, extra: Partial<GuidedBrainstormStepProps> = {}, initialBudget: BudgetProfile = 'eco') {
    const document = new TestDocument();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', { document, HTMLIFrameElement: class {}, matchMedia: () => ({ matches: true }),
      addEventListener() {}, removeEventListener() {}, localStorage: memoryStorage() });
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('crypto', { randomUUID: () => 'paste-key' });
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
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
      }),
      resetGuidedSession: vi.fn(),
      getL0Models: vi.fn(async () => ({ models: [], auto_selected: null })),
      getModelCatalog: vi.fn(async () => ({ ...BUILTIN_MODEL_CATALOG, cache: {} })),
      getLineupProfiles: vi.fn(async () => ({ profiles: [], last_used: null })),
      saveLineupProfile: vi.fn(),
      deleteLineupProfile: vi.fn(),
      saveLastUsedLineup: vi.fn(async () => ({ profiles: [], last_used: null })),
      checkRfc: vi.fn(async () => readiness),
      recommendBlueprint: vi.fn<BatonApiClient['recommendBlueprint']>()
        .mockImplementation(async () => ({ recommendation: structuredClone(small), readiness })),
      getRolesConfig: vi.fn(async () => ({ budget_profile: initialBudget })),
      proposeBindings: vi.fn<() => Promise<ProposeBindingsResponse>>(),
    };
    const api = fakeApi([]);
    const onLaunched = vi.fn();
    const container = document.createElement('div');
    const root = createRoot(container as unknown as HTMLElement);
    const element = () => createElement(GuidedBrainstormStep, {
      locale: 'en', lineup: LINEUP, onLaunched, api, projectPath: '/repo', services: services as never, ...extra,
    });
    await act(async () => root.render(element()));
    const find = (name: string) => findNode(container, (_node, props) =>
      typeof props.className === 'string' && props.className.split(' ').includes(name));
    const byClass = (name: string) => {
      const node = find(name);
      if (!node) throw new Error(`Expected .${name} in: ${container.textContent}`);
      return node;
    };
    const settle = async () => act(async () => { await vi.advanceTimersByTimeAsync(500); });
    const call = async (name: string, handler: string, event?: unknown) => act(async () => {
      (reactProps(byClass(name))[handler] as (event?: unknown) => void)(event);
    });
    const openDialog = () => findNode(container, (node) =>
      node.nodeName === 'DIALOG' && (node as unknown as { open?: boolean }).open === true);
    const type = async (value: string) => call('rfc-step__markdown', 'onChange', { currentTarget: { value } });
    return { container, doc: document, services, api, onLaunched, state, root, find, byClass, openDialog, settle, call, type,
      rerender: async (next: Partial<GuidedBrainstormStepProps>) => {
        extra = { ...extra, ...next };
        await act(async () => root.render(element()));
      },
      remount: async () => {
        await act(async () => root.unmount());
        const next = createRoot(container as unknown as HTMLElement);
        await act(async () => next.render(element()));
        return next;
      } };
  }

  afterEach(() => vi.useRealTimers());

  const budgetRecommendation = (budget: BudgetProfile, model: string) => ({
    ...small, size: 'medium' as const, flow: 'full' as const, flow_reason: 'size_not_small',
    reason_code: 'medium_relay', panelists: [], panel_blocked: null,
    lineup: { roles: LINEUP.roles, model_overrides: { planner: model }, size: 'medium' as const, budget },
  });

  test.each([false, true])('refreshes a pasted blueprint after saving defaults (customized=%s)', async (customized) => {
    const before = budgetRecommendation('balanced', 'claude_sub:claude-opus-5-5@high');
    const after = budgetRecommendation('eco', 'claude_sub:claude-sonnet-5-5@medium');
    const saved = blankSession();
    saved.brainstorm.guided_entry = 'paste';
    saved.brainstorm.guided_pasted_rfc = RFC;
    saved.workflow.lineup = { ...before.lineup, ...(customized ? { customized } : {}) };
    const lane = await mount(saved, { defaultsVersion: 1 }, 'balanced');
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation: before, readiness });
    await lane.settle();
    expect(lane.services.recommendBlueprint).toHaveBeenCalledOnce();
    expect(lane.byClass('guided-launch-bar__team').textContent).toContain('Claude Opus 5.5');
    lane.services.getRolesConfig.mockResolvedValue({ budget_profile: 'eco' });
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation: after, readiness });
    await lane.rerender({ defaultsVersion: 2 });
    expect(lane.services.recommendBlueprint).toHaveBeenCalledTimes(2);
    expect(lane.services.recommendBlueprint).toHaveBeenLastCalledWith(RFC);
    const visible = lane.byClass('guided-launch-bar__team').textContent;
    expect(visible).toContain(customized ? 'Claude Opus 5.5' : 'Claude Sonnet 5.5');
    expect(lane.container.textContent).toContain(customized ? 'Custom lineup - does not change with the budget profile'
      : 'Lineup recommended for "Eco" budget');
    const expected = customized ? { ...before.lineup, customized: true } : after.lineup;
    expect(lane.state.session.workflow.lineup).toEqual(expected);
    await lane.call('action-dock__primary', 'onClick');
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({ lineup: expected }));
    expect(lane.services.saveLastUsedLineup).toHaveBeenCalledWith(expect.objectContaining({
      roles: LINEUP.roles,
      model_overrides: customized ? before.lineup.model_overrides : {},
    }));
    await act(async () => lane.root.unmount());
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
    expect(lane.services.recommendBlueprint).not.toHaveBeenCalled();
    lane.services.getRolesConfig.mockResolvedValue({ budget_profile: 'eco' });
    lane.services.recommendBlueprint.mockResolvedValue({ recommendation: after, readiness });
    await lane.rerender({ defaultsVersion: 2 });
    expect(lane.services.recommendBlueprint.mock.calls).toEqual([[RFC, 'medium']]);
    expect(lane.byClass('guided-launch-bar__team').textContent).toContain('Claude Sonnet 5.5');
    expect(lane.state.session.workflow.lineup).toEqual(after.lineup);
    await act(async () => lane.root.unmount());
  });

  test('a replan confirms its own RFC bindings and a failed proposal leaves no rows', async () => {
    const command = 'python -m unittest';
    const criterion = { index: 1, text: 'The revised tests pass.' };
    const revisedRfc = RFC.replace('The tests pass.', criterion.text);
    const parentRunId = 'run-parent';
    const revised = blankSession();
    revised.active_run_id = parentRunId;
    revised.brainstorm = { ...revised.brainstorm, latest_rfc_draft: revisedRfc,
      guided_draft_parent_run_id: parentRunId,
      replan_contexts: { [parentRunId]: JSON.stringify({ run_id: parentRunId, run_summary: 'Build failed' }) },
      guided_turn_snapshot: JSON.stringify(turnResult('Revised blueprint', true, {
        rfc_markdown: revisedRfc, recommendation: small,
      })),
    };
    revised.workflow = { ...revised.workflow, mode: small.mode, lineup: small.lineup };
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
    await replan.call('guided-launch-bar__confirm-start', 'onClick');
    await replan.settle();
    expect.soft(replan.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      rfc_markdown: revisedRfc, criterion_bindings: [{ ...proposed, source: 'human_confirmed' }],
    }));
    await act(async () => replan.root.unmount());

    const failed = await mount(blankSession());
    failed.services.proposeBindings.mockResolvedValue({ status: 'failed', criteria: [{ index: 1, text: 'The tests pass.' }],
      commands: [command], bindings: [], model: null, error: 'Proposal failed' });
    await failed.type(RFC);
    await failed.settle();
    await failed.settle();
    await failed.call('action-dock__primary', 'onClick');
    expect(failed.container.textContent).toContain(launchCopy.bindingsUnavailable);
    expect.soft(Boolean(bindingTable(failed)), 'failed proposals render no table rows').toBe(false);
    await failed.call('guided-launch-bar__confirm-start', 'onClick');
    await failed.settle();
    expect(failed.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.not.objectContaining({
      criterion_bindings: expect.anything(),
    }));
    expect(failed.onLaunched).toHaveBeenCalledWith('run-42');
    await act(async () => failed.root.unmount());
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
    await lane.settle();
    await lane.settle();
    expect(lane.services.checkRfc).toHaveBeenCalledWith(RFC);
    expect(lane.services.recommendBlueprint).toHaveBeenCalledWith(RFC);
    expect(lane.find('guided-brainstorm__composer')).toBeUndefined();
    expect(lane.container.textContent).toContain(launchCopy.flowLean);
    expect(lane.state.session.brainstorm).toMatchObject({ guided_entry: 'paste', guided_pasted_rfc: RFC });

    await lane.call('action-dock__primary', 'onClick');
    expect(lane.openDialog()).toBeDefined();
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
    await act(async () => lane.root.unmount());
  });

  test('preview lineup, mode and upgrade edits stay ephemeral until launch is confirmed', async () => {
    const renderBar = vi.spyOn(launchBarModule, 'GuidedLaunchBar');
    try {
      const saved = blankSession();
      saved.brainstorm.guided_entry = 'paste';
      saved.brainstorm.guided_pasted_rfc = RFC;
      const lane = await mount(saved);
      await lane.settle();
      await lane.settle();
      const bar = renderBar.mock.lastCall?.[0];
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
      await lane.call('action-dock__primary', 'onClick');
      expect(lane.openDialog()).toBeDefined();
      const back = findNode(lane.container, (node) => node.nodeName === 'BUTTON' && node.textContent === launchCopy.back);
      expect(back).toBeDefined();
      await act(async () => { (reactProps(back!).onClick as () => void)(); });
      await lane.settle();
      expect(lane.openDialog()).toBeUndefined();
      expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();
      expect(lane.services.saveGuidedSession).toHaveBeenCalledTimes(saves);
      expect(lane.services.saveLastUsedLineup).not.toHaveBeenCalled();
      expect(lane.api.startRun).not.toHaveBeenCalled();
      await lane.call('action-dock__primary', 'onClick');
      expect(lane.openDialog()).toBeDefined();
      await lane.call('guided-launch-bar__confirm-start', 'onClick');
      await lane.settle();
      expect(lane.api.startRun).toHaveBeenCalledOnce();
      expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({
        mode: 'panel',
        lineup: expect.objectContaining({ model_overrides: { planner: 'claude_sub:claude-fable-5-2@high' } }),
      }));
      expect(lane.services.saveGuidedSession.mock.calls.length).toBeGreaterThan(saves);
      expect(lane.services.saveLastUsedLineup).toHaveBeenCalledOnce();
      await act(async () => lane.root.unmount());
    } finally {
      renderBar.mockRestore();
    }
  });

  test('a blocked launch only explains why and never opens the confirmation or starts', async () => {
    const saved = blankSession();
    saved.brainstorm.guided_entry = 'paste';
    saved.brainstorm.guided_pasted_rfc = RFC;
    const reason = MESSAGES.en.guided.m3.readiness.noGit;
    const lane = await mount(saved, {
      launchResult: { state: 'blocked', pendingCount: 1, items: [{ code: 'launch_blocked', message: reason }] },
    });
    await lane.settle();
    await lane.settle();
    expect(reactProps(lane.byClass('action-dock__primary'))['aria-disabled']).toBe(true);
    await lane.call('action-dock__primary', 'onClick');
    const popover = findNode(lane.doc.body as unknown as TestNode, (node) =>
      node.nodeName === 'DIV' && String(reactProps(node).className ?? '').split(' ').includes('action-dock__reason'));
    expect(popover).toBeDefined();
    expect(popover!.textContent).toContain(reason);
    expect(lane.openDialog()).toBeUndefined();
    expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();
    expect(lane.api.startRun).not.toHaveBeenCalled();
    await act(async () => lane.root.unmount());
  });

  test('leaving the page closes an open confirmation and returning restores the launch action', async () => {
    const saved = blankSession();
    saved.brainstorm.guided_entry = 'paste';
    saved.brainstorm.guided_pasted_rfc = RFC;
    const lane = await mount(saved);
    await lane.settle();
    await lane.settle();
    await lane.call('action-dock__primary', 'onClick');
    expect(lane.openDialog()).toBeDefined();
    await lane.rerender({ active: false });
    expect(lane.openDialog()).toBeUndefined();
    expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();
    await lane.rerender({ active: true });
    expect(lane.openDialog()).toBeUndefined();
    expect(reactProps(lane.byClass('action-dock__primary'))['data-primary']).toBe('true');
    expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();
    await lane.call('action-dock__primary', 'onClick');
    expect(lane.openDialog()).toBeDefined();
    expect(lane.container.textContent).toContain('Health endpoint');
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ rfc_markdown: RFC }));
    expect(lane.onLaunched).toHaveBeenCalledWith('run-42');
    await act(async () => lane.root.unmount());
  });

  test.each([
    ['role_provider_not_ready', ['role_provider_not_ready']],
    ['managed lineup not_ready', ['lineup_unavailable']],
  ] as const)('shows the server hint for a %s refusal', async (_label, codes) => {
    const lane = await mount(blankSession());
    await lane.type(RFC);
    await lane.settle();
    await lane.settle();
    const entry: LaunchNotReadyEntry = {
      role: 'planner', provider: 'claude_sub', reason: 'not_authenticated',
      login_cmd: 'claude auth login', api_key_env: null,
    };
    lane.api.startRun.mockRejectedValueOnce(new ApiError(409, 'Launch selection rejected', {
      code: 'LAUNCH_PREFLIGHT', codes: [...codes], not_ready: [entry],
    }));
    await lane.call('action-dock__primary', 'onClick');
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(lane.container.textContent).toContain(MESSAGES.en.guided.m3.launch.notReadyTitle);
    expect(lane.container.textContent).toContain('Claude Code for planner is not signed in. Run claude auth login in a terminal.');
    expect(lane.state.session.workflow.guided_pending_launch).toBeNull();
    expect(lane.state.session.brainstorm.guided_pasted_rfc).toBe(RFC);
    expect(lane.onLaunched).not.toHaveBeenCalled();
    await act(async () => lane.root.unmount());
  });

  test('shows the login unverified badge for a ready tool whose sign-in is unconfirmed', async () => {
    const lane = await mount(blankSession(), { authUnverified: ['claude_sub'] });
    await lane.type(RFC);
    await lane.settle();
    await lane.settle();
    expect(lane.container.textContent).toContain(MESSAGES.en.guided.setup.loginUnverified);
    await act(async () => lane.root.unmount());
  });

  test('forwards fallback warnings from a successful launch', async () => {
    const lane = await mount(blankSession());
    await lane.type(RFC);
    await lane.settle();
    await lane.settle();
    const warning: RoleFallbackWarning = {
      code: 'role_fallback_only', role: 'planner', provider: 'claude_sub', fallback: 'codex_sub',
      reason: 'not_authenticated', login_cmd: 'claude auth login', api_key_env: null,
    };
    lane.api.startRun.mockResolvedValueOnce({ run_id: 'run-42', warnings: [warning] });
    await lane.call('action-dock__primary', 'onClick');
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(lane.onLaunched).toHaveBeenCalledWith('run-42', [warning]);
    await act(async () => lane.root.unmount());
  });

  test('keeps both paths, waits for a fresh recommendation and restores the lean switch after a refresh', async () => {
    const saved = blankSession();
    saved.brainstorm.guided_entry = 'paste';
    saved.brainstorm.guided_pasted_rfc = RFC;
    saved.workflow = { ...saved.workflow, mode: 'overnight', guided_lean_flow: false,
      lineup: { roles: LINEUP.roles, model_overrides: {}, size: 'small' } };
    const lane = await mount(saved);
    await lane.settle();
    await lane.settle();
    expect(lane.services.recommendBlueprint).toHaveBeenCalledOnce();
    const leanSwitch = () => findNode(lane.byClass('guided-launch-bar__flow'), (node) => node.nodeName === 'INPUT')!;
    expect(reactProps(leanSwitch()).checked).toBe(false);
    expect(lane.container.textContent).toContain(launchCopy.flowWhy.lean_flow_off);

    let completeRecommendation!: () => void;
    lane.services.recommendBlueprint.mockImplementationOnce(() => new Promise((resolve) => {
      completeRecommendation = () => resolve({ recommendation: small, readiness });
    }));
    await lane.type(`${RFC}\nMore detail.`);
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(true);
    expect(lane.container.textContent).not.toContain(pasteCopy.recommending);
    await lane.settle();
    expect(lane.services.recommendBlueprint).toHaveBeenLastCalledWith(`${RFC}\nMore detail.`);
    expect(lane.container.textContent).toContain(pasteCopy.recommending);
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(true);
    await act(async () => completeRecommendation());
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(false);

    await lane.call('guided-brainstorm__entry-switch', 'onClick');
    expect(lane.find('guided-brainstorm__composer')).toBeDefined();
    expect(reactProps(lane.byClass('rfc-step__markdown')).value).toBe(`${RFC}\nMore detail.`);
    await lane.settle();
    expect(lane.state.session.brainstorm.guided_entry).toBe('chat');
    await lane.type(RFC);
    expect(lane.find('guided-brainstorm__composer')).toBeUndefined();
    await lane.settle();
    await lane.settle();

    const root = await lane.remount();
    await lane.settle();
    await lane.settle();
    expect(reactProps(lane.byClass('rfc-step__markdown')).value).toBe(RFC);
    expect(reactProps(leanSwitch()).checked).toBe(false);
    await lane.call('action-dock__primary', 'onClick');
    expect(lane.container.textContent).toContain(launchCopy.flowWhy.lean_flow_off);
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({ rfc_markdown: RFC, lean_flow: false }));
    await act(async () => root.unmount());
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
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(lane.api.startRun).toHaveBeenCalledOnce();

    await lane.type('   ');
    await lane.settle();
    expect(lane.find('guided-launch-bar')).toBeUndefined();
    await act(async () => lane.root.unmount());
  });

  const readinessCopy = MESSAGES.en.guided.m3.readiness;
  const smallTeam = { roles: LINEUP.roles, model_overrides: {}, size: 'small' as const };

  test('a blocked workspace keeps the start disabled and links its reason to Workspace & tools', async () => {
    const onOpenSetup = vi.fn();
    const lane = await mount(blankSession(), { launchBlock: readinessCopy.noGit, onOpenSetup });
    await lane.type(RFC);
    await lane.settle();
    await lane.settle();
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(true);
    expect(lane.container.textContent).toContain(readinessCopy.launchBlocked.replace('{reason}', readinessCopy.noGit));
    await lane.call('guided-brainstorm__open-setup', 'onClick');
    expect(onOpenSetup).toHaveBeenCalledOnce();
    await act(async () => lane.root.unmount());
  });

  test('readiness is checked again right before a new launch; a blocked check saves and sends nothing', async () => {
    const checkReadiness = vi.fn(async () => false);
    const lane = await mount(blankSession(), { checkReadiness });
    await lane.type(RFC);
    await lane.settle();
    await lane.settle();
    await lane.call('action-dock__primary', 'onClick');
    expect(checkReadiness).not.toHaveBeenCalled();
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(checkReadiness).toHaveBeenCalledExactlyOnceWith(smallTeam);
    expect(lane.api.startRun).not.toHaveBeenCalled();
    expect(lane.state.session.workflow.launch_request_id).toBeNull();
    expect(lane.state.session.workflow.guided_pending_launch).toBeUndefined();
    expect(lane.find('guided-launch-bar__confirm')).toBeUndefined();

    checkReadiness.mockResolvedValueOnce(true);
    await lane.call('action-dock__primary', 'onClick');
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(checkReadiness).toHaveBeenCalledTimes(2);
    expect(lane.api.startRun).toHaveBeenCalledOnce();
    await act(async () => lane.root.unmount());
  });

  test('a saved pending launch is sent again unchanged, without a new readiness check', async () => {
    const pending = { rfc_markdown: RFC, mode: 'overnight' as const, lineup: smallTeam, preset: null, launch_request_id: 'saved-key' };
    const saved = blankSession();
    saved.brainstorm.guided_entry = 'paste';
    saved.brainstorm.guided_pasted_rfc = RFC;
    saved.workflow = { ...saved.workflow, mode: 'overnight', launch_request_id: 'saved-key',
      guided_pending_launch: JSON.stringify(pending), lineup: smallTeam };
    const checkReadiness = vi.fn(async () => false);
    const lane = await mount(saved, { checkReadiness, launchBlock: readinessCopy.noTeam });
    await lane.settle();
    await lane.settle();
    await lane.call('action-dock__primary', 'onClick');
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(checkReadiness).not.toHaveBeenCalled();
    expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(pending);
    await act(async () => lane.root.unmount());
  });

  test('restores and edits the original RFC directly while revising a stopped run', async () => {
    const revising = blankSession();
    revising.active_run_id = 'run-1';
    revising.brainstorm.latest_rfc_draft = RFC;
    revising.brainstorm.replan_contexts = { 'run-1': JSON.stringify({ run_summary: 'Failed', failed_tasks: [], last_errors: {} }) };
    revising.workflow = { ...revising.workflow, mode: 'overnight', lineup: small.lineup };
    const lane = await mount(revising, { allowReplanLaunch: true });
    await lane.settle();
    await lane.settle();
    expect(reactProps(lane.byClass('rfc-step__markdown')).value).toBe(RFC);
    expect(lane.container.textContent).toContain(pasteCopy.editTitle.split('RFC')[0]);
    const edited = `${RFC}\n- Keep docs/ARCHITECTURE.md in allowed_paths.\n`;
    await lane.type(edited);
    await lane.settle();
    await lane.settle();
    expect(reactProps(lane.byClass('action-dock__primary')).disabled).toBe(false);
    await lane.call('action-dock__primary', 'onClick');
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(lane.api.startRun).toHaveBeenCalledOnce();
    expect(lane.api.startRun).toHaveBeenCalledWith(expect.objectContaining({ rfc_markdown: edited }));
    await act(async () => lane.root.unmount());
  });

  test('a carried draft preserves history and unsent text through two round trips until Send', async () => {
    const draft = '# Health endpoint\n\n## Goals\n- Provide a health endpoint.\n';
    const unsent = 'Keep these notes.  ';
    const carriedDraft = { text: draft, token: 'carry-1' };
    const combined = `${unsent}\n\n${draft}`;
    const saved = blankSession();
    saved.brainstorm.guided_entry = 'paste';
    saved.brainstorm.guided_pasted_rfc = draft;
    saved.brainstorm.guided_input = unsent;
    const history: GuidedSession['brainstorm']['messages'] = [
      { role: 'user', content: 'Build a health endpoint' },
      { role: 'assistant', content: 'Who is it for?' },
    ];
    saved.brainstorm.messages = history;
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
    const remounted = await lane.remount();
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
    await act(async () => remounted.unmount());
  });

  test('a fresh carry token can append the same text', async () => {
    const text = 'A pasted draft';
    const lane = await mount(blankSession(), { carriedDraft: { text, token: 'carry-1' } });

    await lane.rerender({ carriedDraft: { text, token: 'carry-2' } });

    expect(reactProps(lane.byClass('guided-brainstorm__input')).value).toBe(`${text}\n\n${text}`);
    expect(lane.api.brainstormChat).not.toHaveBeenCalled();
    await act(async () => lane.root.unmount());
  });

  test('the shared paste action carries the draft locally when the host has no callback', async () => {
    const renderPaste = vi.spyOn(rfcStepModule, 'RfcStep');
    const draft = 'Build a health endpoint.';
    const hints = [{ command: 'python -m unittest', source: 'pyproject.toml' }];
    const saved = blankSession();
    saved.brainstorm.guided_entry = 'paste';
    saved.brainstorm.guided_input = 'Keep these notes.';
    saved.brainstorm.guided_pasted_rfc = draft;
    saved.brainstorm.messages = [{ role: 'assistant', content: 'Who is it for?' }];
    const lane = await mount(saved, { hints });
    lane.services.checkRfc.mockResolvedValue({ ...readiness, safe_for_overnight: false });

    try {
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
    } finally {
      renderPaste.mockRestore();
      await act(async () => lane.root.unmount());
    }
  });

  test('passes the default-config flag straight to the launch bar', async () => {
    const saved = blankSession();
    saved.brainstorm.guided_entry = 'paste';
    saved.brainstorm.guided_pasted_rfc = RFC;
    const renderLaunchBar = vi.spyOn(launchBarModule, 'GuidedLaunchBar');
    const lane = await mount(saved, { configIsDefault: true });
    try {
      lane.services.recommendBlueprint.mockResolvedValue({ recommendation: small, readiness });
      await lane.settle();
      expect(renderLaunchBar.mock.lastCall?.[0].configIsDefault).toBe(true);
      await lane.rerender({ configIsDefault: false });
      await lane.settle();
      expect(renderLaunchBar.mock.lastCall?.[0].configIsDefault).toBe(false);
    } finally {
      renderLaunchBar.mockRestore();
      await act(async () => lane.root.unmount());
    }
  });

  test('includes scenes in launchRequest only when non-empty and not a revision launch, and passes sceneModeOn from actual request', async () => {
    const emptyScenes = {
      backend_core: { review: [], execute: [] },
      backend_bulk: { review: [], execute: [] },
      frontend_core: { review: [], execute: [] },
      frontend_bulk: { review: [], execute: [] },
      copy_core: { review: [], execute: [] },
      copy_bulk: { review: [], execute: [] },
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

    const saved = blankSession();
    saved.brainstorm.guided_entry = 'paste';
    saved.brainstorm.guided_pasted_rfc = RFC;
    const renderLaunchBar = vi.spyOn(launchBarModule, 'GuidedLaunchBar');
    const lane = await mount(saved, { sceneTable: activeScenes });
    try {
      lane.services.recommendBlueprint.mockResolvedValue({ recommendation: small, readiness });
      await lane.settle();
      expect(renderLaunchBar.mock.lastCall?.[0].sceneModeOn).toBe(true);

      await lane.rerender({ sceneTable: null });
      await lane.settle();
      expect(renderLaunchBar.mock.lastCall?.[0].sceneModeOn).toBe(false);
    } finally {
      renderLaunchBar.mockRestore();
      await act(async () => lane.root.unmount());
    }

    // Revision launch (has replan parent + allowReplanLaunch) never includes scenes
    const revSession = blankSession();
    revSession.active_run_id = 'run-parent';
    revSession.brainstorm.replan_contexts = { 'run-parent': { run_summary: 'stopped' } };
    revSession.brainstorm.guided_entry = 'paste';
    revSession.brainstorm.guided_pasted_rfc = RFC;
    const renderRevBar = vi.spyOn(launchBarModule, 'GuidedLaunchBar');
    const revLane = await mount(revSession, { allowReplanLaunch: true, sceneTable: activeScenes });
    try {
      revLane.services.recommendBlueprint.mockResolvedValue({ recommendation: small, readiness });
      await revLane.settle();
      expect(renderRevBar.mock.lastCall?.[0].sceneModeOn).toBe(false);
    } finally {
      renderRevBar.mockRestore();
      await act(async () => revLane.root.unmount());
    }
  });

  test('the pause switch starts off on every visit, is not kept in the session, and sends pause_after_plan only when on', async () => {
    const pauseSwitch = (lane: { byClass(name: string): TestNode }) =>
      findNode(lane.byClass('guided-launch-bar__pause'), (node) => node.nodeName === 'INPUT')!;
    const turnOn = async (lane: { byClass(name: string): TestNode }) => act(async () => {
      (reactProps(pauseSwitch(lane)).onChange as (event: object) => void)({ currentTarget: { checked: true } });
    });

    const off = await mount(blankSession());
    await off.type(RFC);
    await off.settle();
    await off.settle();
    expect(reactProps(pauseSwitch(off)).checked).toBe(false);
    await off.call('action-dock__primary', 'onClick');
    await off.call('guided-launch-bar__confirm-start', 'onClick');
    await off.settle();
    expect(off.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.not.objectContaining({ pause_after_plan: expect.anything() }));
    await act(async () => off.root.unmount());

    const lane = await mount(blankSession());
    await lane.type(RFC);
    await lane.settle();
    await lane.settle();
    await turnOn(lane);
    expect(reactProps(pauseSwitch(lane)).checked).toBe(true);
    await lane.settle();
    expect(JSON.stringify(lane.state.session)).not.toContain('pause');
    // Leaving the launch step and coming back starts with the switch off again.
    const root = await lane.remount();
    await lane.settle();
    await lane.settle();
    expect(reactProps(pauseSwitch(lane)).checked).toBe(false);
    await turnOn(lane);
    await lane.call('action-dock__primary', 'onClick');
    expect(reactProps(pauseSwitch(lane)).checked).toBe(true);
    await lane.call('guided-launch-bar__confirm-start', 'onClick');
    await lane.settle();
    expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ rfc_markdown: RFC, pause_after_plan: true }));
    await act(async () => root.unmount());
  });

  test('a revision launch shows no pause switch and sends no pause_after_plan', async () => {
    const revising = blankSession();
    revising.active_run_id = 'run-1';
    revising.brainstorm.latest_rfc_draft = RFC;
    revising.brainstorm.replan_contexts = { 'run-1': JSON.stringify({ run_summary: 'Failed', failed_tasks: [], last_errors: {} }) };
    revising.workflow = { ...revising.workflow, mode: 'overnight', lineup: small.lineup };
    const renderBar = vi.spyOn(launchBarModule, 'GuidedLaunchBar');
    const lane = await mount(revising, { allowReplanLaunch: true });
    try {
      await lane.settle();
      await lane.settle();
      expect(renderBar.mock.lastCall?.[0].pauseAfterPlan).toBeNull();
      expect(lane.find('guided-launch-bar__pause')).toBeUndefined();
      await lane.call('action-dock__primary', 'onClick');
      await lane.call('guided-launch-bar__confirm-start', 'onClick');
      await lane.settle();
      expect(lane.api.startRun).toHaveBeenCalledExactlyOnceWith(expect.not.objectContaining({ pause_after_plan: expect.anything() }));
    } finally {
      renderBar.mockRestore();
      await act(async () => lane.root.unmount());
    }
  });

  describe('repair escalation on the confirmation', () => {
    const repairCopy = REPAIR_COPY.en;
    const team = { roles: LINEUP.roles, model_overrides: {}, size: 'small' as const };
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
    const toggle = (lane: Lane, checked: boolean) => act(async () => {
      (reactProps(repairSwitch(lane)).onChange as (event: object) => void)({ currentTarget: { checked } });
    });
    const repairText = (lane: Lane) => lane.byClass('guided-launch-bar__repair').textContent;
    const status = (lane: Lane) => reactProps(lane.byClass('guided-launch-bar__repair'))['data-repair-status'];
    const confirmDisabled = (lane: Lane) => reactProps(lane.byClass('guided-launch-bar__confirm-start')).disabled;
    async function open(lane: Lane) {
      await lane.type(RFC);
      await lane.settle();
      await lane.settle();
      await lane.call('action-dock__primary', 'onClick');
      await lane.settle();
    }

    test('starts off, shows the server path, and sends the snapshot the user saw without changing the team', async () => {
      const api = repairApi(async (body) => ({ repair_snapshot: snapshotFor(body.allow_repair_effort_step_up === true) }));
      const lane = await mount(blankSession(), { api });
      await open(lane);
      expect(api.previewRepair).toHaveBeenCalledExactlyOnceWith({ lineup: team, allow_repair_effort_step_up: false },
        expect.any(AbortSignal));
      expect(reactProps(repairSwitch(lane)).checked).toBe(false);
      expect(status(lane)).toBe('ready');
      for (const shown of [repairCopy.stepUpOff, repairCopy.restrictions.locked, `${repairCopy.handTo} `, repairCopy.milestone,
        'opus-x Medium', 'gpt-y High']) expect(repairText(lane)).toContain(shown);

      const workflow = structuredClone(lane.state.session.workflow);
      const saves = lane.services.saveGuidedSession.mock.calls.length;
      await toggle(lane, true);
      await lane.settle();
      expect(api.previewRepair).toHaveBeenLastCalledWith({ lineup: team, allow_repair_effort_step_up: true }, expect.any(AbortSignal));
      expect(repairText(lane)).toContain('opus-x Medium → opus-x High');
      // Ticking the switch is not a team or project preference.
      expect(lane.services.saveGuidedSession).toHaveBeenCalledTimes(saves);
      expect(lane.state.session.workflow).toEqual(workflow);

      await lane.call('guided-launch-bar__confirm-start', 'onClick');
      await lane.settle();
      expect(api.startRun).toHaveBeenCalledExactlyOnceWith({ rfc_markdown: RFC, mode: 'overnight', lineup: team, preset: null,
        launch_request_id: 'paste-key', allow_repair_effort_step_up: true, repair_snapshot: snapshotFor(true) });
      const persisted = lane.services.saveGuidedSession.mock.calls
        .map(([patch]) => (patch.workflow as Record<string, unknown> | undefined)?.guided_pending_launch)
        .find((value) => typeof value === 'string');
      expect(JSON.parse(persisted as string)).toMatchObject({ launch_request_id: 'paste-key', allow_repair_effort_step_up: true,
        repair_snapshot: snapshotFor(true) });
      expect(lane.services.saveLastUsedLineup).toHaveBeenCalledOnce();
      expect(JSON.stringify(lane.services.saveLastUsedLineup.mock.calls)).not.toContain('repair');
      await act(async () => lane.root.unmount());
    });

    test('late and stale previews are dropped; a failed preview blocks only the switched-on launch', async () => {
      const calls: { body: RepairPreviewRequest; signal: AbortSignal; resolve(value: { repair_snapshot: RepairSnapshot }): void;
        reject(error: unknown): void }[] = [];
      const api = repairApi((body, signal) => new Promise((resolve, reject) => { calls.push({ body, signal, resolve, reject }); }));
      const lane = await mount(blankSession(), { api });
      await open(lane);
      await toggle(lane, true);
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
      const renderBar = vi.spyOn(launchBarModule, 'GuidedLaunchBar');
      try {
        await lane.rerender({});
        await act(async () => { renderBar.mock.lastCall![0].onUpgradesApplied!({ lineup: nextTeam }); });
      } finally {
        renderBar.mockRestore();
      }
      expect(calls[2].body).toEqual({ lineup: expect.objectContaining({ model_overrides: nextTeam.model_overrides }),
        allow_repair_effort_step_up: true });
      expect(status(lane)).toBe('loading');
      expect(confirmDisabled(lane)).toBe(true);
      await act(async () => calls[2].reject(new ApiError(500, 'offline')));
      expect(status(lane)).toBe('failed');
      expect(repairText(lane)).toContain(repairCopy.failed);
      expect(confirmDisabled(lane)).toBe(true);
      await lane.call('guided-launch-bar__confirm-start', 'onClick');
      await lane.settle();
      expect(api.startRun).not.toHaveBeenCalled();

      // Turning the switch off continues on the current team even when the preview fails again.
      await toggle(lane, false);
      await act(async () => calls[3].reject(new ApiError(500, 'offline')));
      expect(repairText(lane)).toContain(repairCopy.failedOff);
      expect(confirmDisabled(lane)).toBe(false);
      await lane.call('guided-launch-bar__confirm-start', 'onClick');
      await lane.settle();
      expect(api.startRun).toHaveBeenCalledOnce();
      const [sent] = api.startRun.mock.calls[0];
      expect(sent).toMatchObject({ launch_request_id: 'paste-key', lineup: { model_overrides: nextTeam.model_overrides } });
      expect(sent).not.toHaveProperty('repair_snapshot');
      expect(sent).not.toHaveProperty('allow_repair_effort_step_up');
      await act(async () => lane.root.unmount());
    });

    test('a 409 REPAIR_PLAN_CHANGED drops the stale authorization and needs a fresh confirmation', async () => {
      let server = snapshotFor(true);
      const api = repairApi(async () => ({ repair_snapshot: server }));
      api.startRun.mockImplementationOnce(async () => {
        server = snapshotFor(true, 'xhigh', 2);
        throw new RepairPlanChangedError({ code: 'REPAIR_PLAN_CHANGED', repair_snapshot: server });
      });
      const lane = await mount(blankSession(), { api });
      await open(lane);
      await toggle(lane, true);
      await lane.settle();
      await lane.call('guided-launch-bar__confirm-start', 'onClick');
      await lane.settle();
      expect(api.startRun).toHaveBeenCalledOnce();
      expect(lane.onLaunched).not.toHaveBeenCalled();
      expect(lane.state.session.workflow).toMatchObject({ guided_pending_launch: null, launch_request_id: null });
      expect(repairText(lane)).toContain(repairCopy.changed);
      expect(repairText(lane)).toContain('opus-x Medium → opus-x XHigh');
      expect(reactProps(repairSwitch(lane)).checked).toBe(true);

      await lane.call('guided-launch-bar__confirm-start', 'onClick');
      await lane.settle();
      expect(api.startRun).toHaveBeenCalledTimes(2);
      expect(api.startRun).toHaveBeenLastCalledWith(expect.objectContaining({ allow_repair_effort_step_up: true,
        repair_snapshot: snapshotFor(true, 'xhigh', 2) }));
      expect(lane.onLaunched).toHaveBeenCalledWith('run-42');
      await act(async () => lane.root.unmount());
    });

    test('a replay after an uncertain start shows the saved choice and sends it unchanged without a new preview', async () => {
      const pending = { rfc_markdown: RFC, mode: 'overnight' as const, lineup: team, preset: null, launch_request_id: 'saved-key',
        allow_repair_effort_step_up: true, repair_snapshot: snapshotFor(true) };
      const saved = blankSession();
      saved.brainstorm.guided_entry = 'paste';
      saved.brainstorm.guided_pasted_rfc = RFC;
      saved.workflow = { ...saved.workflow, mode: 'overnight', launch_request_id: 'saved-key',
        guided_pending_launch: JSON.stringify(pending), lineup: team };
      const api = repairApi(async () => ({ repair_snapshot: snapshotFor(false) }));
      api.startRun.mockRejectedValueOnce(new ApiError(0, 'timed out'));
      const lane = await mount(saved, { api });
      await lane.settle();
      await lane.settle();
      await lane.call('action-dock__primary', 'onClick');
      expect(status(lane)).toBe('saved');
      expect(reactProps(repairSwitch(lane))).toMatchObject({ checked: true, disabled: true });
      expect(repairText(lane)).toContain('opus-x Medium → opus-x High');
      for (let attempt = 0; attempt < 2; attempt += 1) {
        await lane.call('guided-launch-bar__confirm-start', 'onClick');
        await lane.settle();
      }
      expect(api.startRun.mock.calls).toEqual([[pending], [pending]]);
      expect(api.previewRepair).not.toHaveBeenCalled();
      await act(async () => lane.root.unmount());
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
