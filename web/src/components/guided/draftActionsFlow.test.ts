import { act, createElement, StrictMode } from 'react';
import { afterAll, afterEach, expect, test, vi } from 'vitest';
import { BatonApiClient, type ApiMode, type GuidedSession, type RfcCheckHintsResult } from '../../api/client';
import { checkRfcReadiness } from '../../api/offlineRfc';
import { MESSAGES } from '../../i18n/messages';
import { dispatchWorkspaceChanged } from '../../lib/workspaceEvents';
import { collectElements, mount as mountDom, propsOf, TestElement, unmountAll } from '../../testSupport/reactDom';
import { RFC_TEMPLATE } from '../inspector/wizard/rfcDraftTools';
import { BUILTIN_MODEL_CATALOG } from './GuidedSetupStep';
import { GuidedWorkbench } from './GuidedWorkbench';

vi.mock('./GuidedSetupStep', async (load) => ({
  ...await load<typeof import('./GuidedSetupStep')>(),
  GuidedSetupStep: () => null,
}));

const paste = MESSAGES.en.guided.pasteRfc;
const actions = paste.draftActions;
const draft = '## Goals\n\nAdd a status page for operators.\n';
const readyDraft = `${draft}\n## Constraints\n\nKeep the existing server.\n\n`
  + '## Verification & Acceptance Criteria\n\n1. The status endpoint returns HTTP 200.\n\n```bash\nnpm test\n```\n';
const unsent = 'Keep these notes.  ';
const history: GuidedSession['brainstorm']['messages'] = [
  { role: 'user', content: 'Build a status page' },
  { role: 'assistant', content: 'Who will use the page?' },
];
const hints: RfcCheckHintsResult = {
  commands: [{ command: 'npm run test', source: 'package.json: vitest run' }],
};

// The shared test DOM only has querySelectorAll; the draft hints read single elements.
const elementPrototype = TestElement.prototype as { querySelector?(selector: string): TestElement | null };
elementPrototype.querySelector = function (this: TestElement, selector: string) { return this.querySelectorAll(selector)[0] ?? null; };
afterAll(() => { delete elementPrototype.querySelector; });

afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function mount({
  apiMode = 'local',
  entry = 'chat',
  markdown = draft,
  formatter,
  getHints = async () => hints,
}: {
  apiMode?: ApiMode;
  entry?: 'chat' | 'paste';
  markdown?: string;
  formatter?: BatonApiClient['formatRfc'];
  getHints?: BatonApiClient['getRfcCheckHints'];
} = {}) {
  const mutations = new Set<() => void>();
  // The shared DOM harness renders React's tree. Deliver observer callbacks after each commit.
  vi.stubGlobal('MutationObserver', class {
    constructor(private notify: () => void) {}
    observe() { mutations.add(this.notify); }
    disconnect() { mutations.delete(this.notify); }
  });
  const writeText = vi.fn<(text: string) => Promise<void>>().mockResolvedValue(undefined);
  vi.stubGlobal('navigator', { clipboard: { writeText } });
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });

  let session: GuidedSession = {
    schema_version: 1, active_stage: 'blueprint', workspace_path: '/repo', active_run_id: null,
    brainstorm: {
      messages: history, checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false,
      guided_entry: entry, guided_input: unsent, guided_pasted_rfc: markdown,
    },
    workflow: {
      mode: 'overnight', lineup: { roles: { brainstorm_and_final_gate: 'codex_sub' }, model_overrides: {} },
      preset: null, panel_enabled: false, launch_request_id: null,
    },
    open_human_gate: null, open_drawer: null,
  };
  const fetch = vi.fn<typeof globalThis.fetch>().mockRejectedValue(new Error('Unexpected request'));
  const client = new BatonApiClient('', fetch);
  client.mode = apiMode;
  vi.spyOn(client, 'withRunWorkspace').mockReturnValue(client);
  let workspace = { path: '/repo', generation: 1 };
  vi.spyOn(client, 'getGuidedSession').mockImplementation(async () => structuredClone({ ...session, workspace }));
  vi.spyOn(client, 'saveGuidedSession').mockImplementation(async ({ brainstorm }) => {
    session = { ...session, brainstorm: { ...session.brainstorm, ...brainstorm } };
    return structuredClone(session);
  });
  vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue({
    path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false,
  });
  const model = { provider: 'test', model: 'local', effort: 'low', spec: 'test:local@low', label: 'Test' };
  if (formatter) client.formatRfc = formatter;
  vi.spyOn(client, 'getL0Models').mockResolvedValue({ models: formatter ? [model] : [], auto_selected: null });
  vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {
    path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24,
  } });
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: null });
  vi.spyOn(client, 'getRolesConfig').mockResolvedValue({
    budget_profile: 'balanced', model_catalog: [], config_path: '', providers: {}, roles: {},
  });
  const check = vi.spyOn(client, 'checkRfc').mockImplementation(async (text) => checkRfcReadiness(text));
  const recommend = vi.spyOn(client, 'recommendBlueprint').mockImplementation(async (text) => ({
    readiness: checkRfcReadiness(text),
    recommendation: {
      mode: 'overnight', preset: null, lineup: null, size: 'medium', reason_code: 'medium_relay',
      explanation_key: 'workflow.medium_relay', fallback: false, size_changed: null, explanation_codes: [],
      substitutions: [], flow: 'full',
    },
  }));
  const loadHints = vi.spyOn(client, 'getRfcCheckHints').mockImplementation(getHints);
  const brainstormChat = vi.spyOn(client, 'brainstormChat');
  const startRun = vi.spyOn(client, 'startRun');
  const proposeBindings = vi.spyOn(client, 'proposeBindings');

  const update = async (change: () => void | Promise<void>) => {
    await act(async () => { await change(); });
    await act(async () => { for (const notify of mutations) notify(); });
  };
  const host = (inHistory?: boolean) => createElement(StrictMode, null, createElement(GuidedWorkbench, {
    client, apiMode, locale: 'en', liveSnapshot: null, onFollowRun: vi.fn(),
    route: inHistory === undefined ? undefined : inHistory ? { view: 'run', runId: 'earlier', stage: 'build' } : { view: 'blueprint' },
  }));
  const { container, render } = await mountDom(host(), { setup: ({ win }) => Object.assign(win, { matchMedia: () => ({ matches: true }) }) });
  const visitHistory = (open: boolean) => render(host(open));
  await act(async () => { for (const notify of mutations) notify(); });

  const find = (className: string) => collectElements(container, (el) => el.className.split(/\s+/).includes(className))[0] ?? null;
  const value = (className: string) => propsOf(find(className)!).value;
  const button = (label: string) => collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === label)[0];
  const click = async (label: string) => {
    const target = button(label);
    expect(target, label).toBeDefined();
    expect(propsOf(target).disabled, label).not.toBe(true);
    await update(() => { target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
  };
  const settle = () => update(async () => { await vi.advanceTimersByTimeAsync(500); });
  const expectLocalActions = () => {
    expect(brainstormChat).not.toHaveBeenCalled();
    expect(startRun).not.toHaveBeenCalled();
    expect(proposeBindings).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  };

  const reopen = () => update(() => {
    workspace = { ...workspace, generation: workspace.generation + 1 };
    dispatchWorkspaceChanged(workspace);
  });
  const edit = (text: string, name = 'guided-brainstorm__input') => update(() => {
    (propsOf(find(name)!).onChange as (e: unknown) => void)({ target: { value: text }, currentTarget: { value: text } });
  });
  const restart = async () => {
    vi.spyOn(client, 'resetGuidedSession').mockImplementation(async () => client.saveGuidedSession({
      brainstorm: { messages: [], guided_entry: 'chat', guided_input: '', guided_pasted_rfc: '', guided_carried_draft_token: null },
    }));
    await click(MESSAGES.en.guided.brainstorm.restart);
    await click(MESSAGES.en.guided.brainstorm.restartConfirmAction);
  };
  return { client, reopen, restart, edit, find, value, button, click, settle, visitHistory, writeText, check, loadHints, recommend,
    expectLocalActions, saved: () => session.brainstorm };
}

test.each([
  { name: 'includes commands and their sources when hints resolve', apiMode: 'local', available: true },
  { name: 'omits the hints section when the endpoint rejects', apiMode: 'local', available: false },
  { name: 'omits the hints section in demo mode', apiMode: 'demo', available: false },
] as const)('$name', async ({ apiMode, available }) => {
  const reject = async () => { throw new Error('Hints unavailable'); };
  const workbench = await mount({ apiMode, getHints: available ? async () => hints : reject });

  expect(workbench.loadHints).not.toHaveBeenCalled();
  await workbench.click(paste.switchToPaste);
  expect(workbench.button(actions.copyFormattingPrompt)).toBeUndefined();
  expect(workbench.loadHints).not.toHaveBeenCalled();
  await workbench.settle();
  expect(workbench.check).toHaveBeenCalledExactlyOnceWith(draft);

  await workbench.click(actions.viewTemplate);
  await workbench.click(actions.copyTemplate);
  expect(workbench.writeText).toHaveBeenLastCalledWith(RFC_TEMPLATE.en);
  await workbench.click(actions.appendMissingSections);
  await workbench.settle();
  const expanded = workbench.value('rfc-step__markdown') as string;
  expect(expanded.startsWith(`${draft}\n`)).toBe(true);
  await workbench.click(actions.appendMissingSections);
  expect(workbench.value('rfc-step__markdown')).toBe(expanded);

  await workbench.click(actions.copyFormattingPrompt);
  const prompt = workbench.writeText.mock.lastCall?.[0];
  expect(prompt).toContain('Never invent requirements or acceptance commands.');
  expect(prompt).toContain(`## Current draft\n\n${expanded}`);
  if (available) {
    expect(prompt).toContain('## Candidate verification commands');
    expect(prompt).toContain('npm run test (Source: package.json: vitest run)');
  } else {
    expect(prompt).not.toContain('## Candidate verification commands');
  }
  expect(workbench.loadHints).toHaveBeenCalledTimes(apiMode === 'local' ? 1 : 0);
  expect(workbench.recommend).not.toHaveBeenCalled();
  workbench.expectLocalActions();
});

test('loads hints for the empty paste box and inserts the five-section template', async () => {
  const workbench = await mount({ markdown: '' });
  await workbench.click(paste.switchToPaste);
  expect(workbench.check).not.toHaveBeenCalled();
  expect(workbench.loadHints).toHaveBeenCalledOnce();

  await workbench.click(actions.fillTemplate);
  await workbench.settle();
  expect(workbench.value('rfc-step__markdown')).toBe(RFC_TEMPLATE.en);
  expect(workbench.check).toHaveBeenCalledExactlyOnceWith(RFC_TEMPLATE.en);
  expect(workbench.loadHints).toHaveBeenCalledOnce();
  expect(workbench.recommend).not.toHaveBeenCalled();
  workbench.expectLocalActions();
});

test.each([false, true])('keeps hints idle while checking a restored draft (check fails: %s)', async (fails) => {
  const workbench = await mount({ entry: 'paste', markdown: readyDraft });
  if (fails) workbench.check.mockRejectedValueOnce(new Error('The readiness endpoint is unavailable'));
  expect(workbench.button(actions.copyFormattingPrompt)).toBeUndefined();
  expect(workbench.loadHints).not.toHaveBeenCalled();

  await workbench.settle();
  expect(workbench.check).toHaveBeenCalledExactlyOnceWith(readyDraft);
  expect(workbench.button(actions.copyFormattingPrompt)).toBeUndefined();
  expect(workbench.loadHints).not.toHaveBeenCalled();
});

test.each(['pending', 'adopted', 'edited', 'restarted', 'history pending', 'history adopted'])('keeps formatting within the same conversation (%s)', async mode => {
  const inHistory = mode.startsWith('history');
  const inFlight = mode.endsWith('pending');
  let finish!: () => void;
  const pending = new Promise<void>(resolve => { finish = resolve; });
  const formatter = vi.fn<BatonApiClient['formatRfc']>(async ({ model_spec }) => {
    await pending;
    return { rfc_markdown: readyDraft, responding_model: model_spec, readiness: checkRfcReadiness(readyDraft) };
  });
  const page = await mount({ entry: 'paste', formatter });
  await page.settle();
  await page.click(actions.formatWithModel);
  await page.click(paste.format.start);
  if (!inFlight) {
    await act(async () => finish());
    await page.click(paste.format.adopt);
  }
  if (mode === 'edited') await page.edit('My edits', 'rfc-step__markdown');
  if (inHistory) await page.visitHistory(true);
  else await page.click(paste.switchToChat);
  if (inFlight) await act(async () => finish());
  if (inHistory) {
    await page.settle();
    expect(page.check).toHaveBeenCalledOnce();
    expect(page.recommend).not.toHaveBeenCalled();
  }
  expect(page.find('rfc-step__markdown')).toBeNull();
  expect(page.button(paste.format.restoreOriginal)).toBeUndefined();
  expect(formatter).toHaveBeenCalledOnce();
  if (mode === 'restarted') {
    await page.restart();
    expect(page.button(paste.format.restoreOriginal)).toBeUndefined();
    expect(page.value('rfc-step__markdown')).toBe('');
    return;
  }
  if (inHistory) await page.visitHistory(false);
  else await page.click(paste.switchToPaste);
  expect(page.button(paste.format.downloadMd)).toBeDefined();
  expect(page.value('rfc-step__markdown')).toBe(inFlight ? draft : mode === 'edited' ? 'My edits' : readyDraft);
  if (!inFlight) await page.click(paste.format.restoreOriginal);
  if (mode === 'edited') await page.click(MESSAGES.en.inspector.cancel);
  expect(page.value('rfc-step__markdown')).toBe(mode === 'edited' ? 'My edits' : draft);
});

test.each(['queued', 'failed', 'added notes', 'replaced', 'cleared', 'restarted'])('carry applies once per conversation (%s)', async mode => {
  const page = await mount({ entry: 'paste' });
  const copy = MESSAGES.en.guided;
  const input = () => page.value('guided-brainstorm__input');
  await page.settle();
  await page.click(actions.carryDraftIntoChat);
  let expected = `${unsent}\n\n${draft}`;
  expect(input()).toBe(expected);
  if (mode === 'failed') vi.mocked(page.client.saveGuidedSession).mockRejectedValueOnce(new Error('offline'));
  if (mode === 'restarted') {
    await page.settle();
    expected = draft;
    await page.restart();
    expect(input()).toBe('');
  } else {
    if (mode === 'added notes' || mode === 'replaced' || mode === 'cleared') {
      expected = mode === 'added notes' ? expected + 'Extra notes' : mode === 'replaced' ? 'Other notes' : '';
      await page.edit(expected);
    }
    if (mode === 'failed') await page.settle();
    await page.reopen();
    await page.click(copy.m3.session.restoreDraft);
    expect(input()).toBe(expected);
  }
  if (mode === 'restarted') await page.edit(draft, 'rfc-step__markdown');
  else await page.click(paste.switchToPaste);
  await page.settle();
  await page.click(actions.carryDraftIntoChat);
  expect(input()).toBe(expected);
  page.expectLocalActions();
});

test('carry switches to chat and appends the draft once across two round trips', async () => {
  const workbench = await mount();
  const combined = `${unsent}\n\n${draft}`;

  for (let round = 0; round < 3; round += 1) {
    await workbench.click(paste.switchToPaste);
    await workbench.settle();
    expect(workbench.find('guided-brainstorm__input')).toBeNull();
    expect(workbench.value('rfc-step__markdown')).toBe(draft);

    await workbench.click(actions.carryDraftIntoChat);
    expect(workbench.find('rfc-step__markdown')).toBeNull();
    expect(workbench.value('guided-brainstorm__input')).toBe(combined);
    const transcript = workbench.find('guided-brainstorm__transcript')!;
    expect(transcript.childNodes.map((message) => message.textContent)).toEqual(
      history.map(({ content }) => expect.stringContaining(content)),
    );
  }

  await workbench.settle();
  expect(workbench.saved()).toMatchObject({
    guided_entry: 'chat', guided_input: combined, guided_pasted_rfc: draft, messages: history,
    guided_carried_draft_token: expect.any(String),
  });
  const previousToken = workbench.saved().guided_carried_draft_token;

  await workbench.click(paste.switchToPaste);
  await workbench.click(actions.appendMissingSections);
  await workbench.settle();
  const expanded = workbench.value('rfc-step__markdown');
  await workbench.click(actions.carryDraftIntoChat);
  expect(workbench.value('guided-brainstorm__input')).toBe(`${combined}\n${expanded}`);
  await workbench.settle();
  expect(workbench.saved().guided_carried_draft_token).not.toBe(previousToken);
  expect(workbench.loadHints).toHaveBeenCalledOnce();
  expect(workbench.recommend).not.toHaveBeenCalled();
  workbench.expectLocalActions();
});
