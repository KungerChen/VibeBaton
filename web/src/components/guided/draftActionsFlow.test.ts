import { act, createElement, StrictMode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { BatonApiClient, type ApiMode, type GuidedSession, type RfcCheckHintsResult } from '../../api/client';
import { checkRfcReadiness } from '../../api/offlineRfc';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument, TestElement } from '../../testSupport/reactDom';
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

class SearchableElement extends TestElement {
  querySelector(selector: string) {
    return collectElements(this, (element) => element !== this && element.closest(selector) === element)[0] ?? null;
  }
}

class WorkbenchDocument extends TestDocument {
  override createElement(tag: string) { return new SearchableElement(tag, this); }
}

let root: Root | undefined;
afterEach(() => {
  act(() => root?.unmount());
  root = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function mount({
  apiMode = 'local',
  entry = 'chat',
  markdown = draft,
  getHints = async () => hints,
}: {
  apiMode?: ApiMode;
  entry?: 'chat' | 'paste';
  markdown?: string;
  getHints?: BatonApiClient['getRfcCheckHints'];
} = {}) {
  const document = new WorkbenchDocument();
  const mutations = new Set<() => void>();
  // The shared DOM harness renders React's tree. Deliver observer callbacks after each commit.
  vi.stubGlobal('MutationObserver', class {
    constructor(private notify: () => void) {}
    observe() { mutations.add(this.notify); }
    disconnect() { mutations.delete(this.notify); }
  });
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', { ...document.defaultView, matchMedia: () => ({ matches: true }) });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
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
  vi.spyOn(client, 'getGuidedSession').mockImplementation(async () => structuredClone(session));
  vi.spyOn(client, 'saveGuidedSession').mockImplementation(async ({ brainstorm }) => {
    session = { ...session, brainstorm: { ...session.brainstorm, ...brainstorm } };
    return structuredClone(session);
  });
  vi.spyOn(client, 'getWorkspaceInfo').mockResolvedValue({
    path: '/repo', is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false,
  });
  vi.spyOn(client, 'getL0Models').mockResolvedValue({ models: [], auto_selected: null });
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

  const container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container as unknown as HTMLElement);
  const update = async (change: () => void | Promise<void>) => {
    await act(async () => { await change(); });
    await act(async () => { for (const notify of mutations) notify(); });
  };
  await update(() => root!.render(createElement(StrictMode, null, createElement(GuidedWorkbench, {
    client, apiMode, locale: 'en', liveSnapshot: null, onFollowRun: vi.fn(),
  }))));

  const find = (className: string) => container.querySelector(`.${className}`);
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

  return { find, value, button, click, settle, writeText, check, loadHints, recommend,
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
