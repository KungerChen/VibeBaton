import { act, createElement, type ChangeEvent, type ComponentProps } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { BatonApiClient, type GuidedSession, type L0ModelsResult, type RfcFormatResult } from '../../api/client';
import { checkRfcReadiness } from '../../api/offlineRfc';
import { MESSAGES } from '../../i18n/messages';
import { collectElements, propsOf, TestDocument } from '../../testSupport/reactDom';
import { LAUNCH_MESSAGES } from '../inspector/wizard/messages';
import { BUILTIN_MODEL_CATALOG, type GuidedSetupStep } from './GuidedSetupStep';
import { GuidedWorkbench } from './GuidedWorkbench';

let setup: ComponentProps<typeof GuidedSetupStep> | undefined;
vi.mock('./GuidedSetupStep', async (load) => ({
  ...await load<typeof import('./GuidedSetupStep')>(),
  GuidedSetupStep: (props: ComponentProps<typeof GuidedSetupStep>) => { setup = props; return null; },
}));

const paste = MESSAGES.zh.guided.pasteRfc;
const { draftActions: actions, format } = paste;
const original = '## Goals\n\n为运维人员添加显示服务健康和最近更新时间的状态页。\n\n'
  + '## Constraints\n\n保留现有接口及响应格式。\n\n'
  + '## Non-Goals\n\n本期不新增登录流程。\n\n'
  + '## Architecture & Deliverables\n\n交付运维状态页。\n\n'
  + '以 `npm test` 验收。  \n';
const formatted = `${original}\n## Verification & Acceptance Criteria\n\n`
  + '1. 状态接口返回 HTTP 200 并显示更新时间。\n\n```bash\nnpm test\n```\n';
const l0Models = {
  models: [
    { provider: 'codex_sub', model: 'gpt-6.2-astra', effort: 'xhigh', spec: 'codex_sub:gpt-6.2-astra@xhigh', label: 'GPT-6.2 Astra' },
    { provider: 'codex_sub', model: 'gpt-6.2-sol', effort: 'medium', spec: 'codex_sub:gpt-6.2-sol@medium', label: 'GPT-6.2 Sol' },
    { provider: 'codex_sub', model: 'gpt-6.1-terra', effort: 'high', spec: 'codex_sub:gpt-6.1-terra@high', label: 'GPT-6.1 Terra' },
  ],
  auto_selected: 'codex_sub:gpt-6.2-astra@xhigh',
} satisfies L0ModelsResult;

function sessionFor(path: string, text: string): GuidedSession {
  return {
    schema_version: 1, active_stage: 'blueprint', workspace_path: path, active_run_id: null,
    brainstorm: {
      messages: [], checklist: [], latest_rfc_draft: '', selected_l0_model: null, has_online_draft: false,
      guided_entry: 'paste', guided_pasted_rfc: text,
    },
    workflow: {
      mode: 'overnight', lineup: { roles: { brainstorm_and_final_gate: 'codex_sub' }, model_overrides: {} },
      preset: null, panel_enabled: false, launch_request_id: null,
    },
    open_human_gate: null, open_drawer: null,
  };
}

let root: Root | undefined;
afterEach(async () => {
  await act(async () => { root?.unmount(); });
  root = undefined;
  setup = undefined;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function mount() {
  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', { ...document.defaultView, matchMedia: () => ({ matches: true }) });
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });

  let session = sessionFor('/repo-a', original);
  const workspaceInfo = (path: string) => ({
    path, is_git_repo: true, branch: 'main', has_commits: true, has_rfc: false,
  });
  let finishFormat!: (result: RfcFormatResult) => void;
  const pending = new Promise<RfcFormatResult>((resolve) => { finishFormat = resolve; });
  const fetch = vi.fn<typeof globalThis.fetch>(async (url, init) => {
    switch (url) {
      case '/api/guided/l0-models': return Response.json(l0Models);
      case '/api/config/roles': return Response.json({
        budget_profile: 'eco', model_catalog: [], config_path: '', providers: {}, roles: {},
      });
      case '/api/rfc/check': {
        const { rfc_markdown } = JSON.parse(String(init?.body));
        return Response.json(checkRfcReadiness(rfc_markdown));
      }
      case '/api/rfc/format': return Response.json(await pending);
      default: throw new Error(`Unexpected request to ${String(url)}`);
    }
  });
  const client = new BatonApiClient('', fetch);
  client.mode = 'local';
  vi.spyOn(client, 'getGuidedSession').mockImplementation(async () => structuredClone(session));
  vi.spyOn(client, 'saveGuidedSession').mockImplementation(async ({ workspace_path, brainstorm }) => {
    session = {
      ...session, workspace_path: workspace_path ?? session.workspace_path,
      brainstorm: { ...session.brainstorm, ...brainstorm },
    };
    return structuredClone(session);
  });
  vi.spyOn(client, 'getWorkspaceInfo').mockImplementation(async () => workspaceInfo(session.workspace_path!));
  vi.spyOn(client, 'getModelCatalog').mockResolvedValue({ ...BUILTIN_MODEL_CATALOG, cache: {
    path: '', fetched_at: null, age_sec: null, stale: false, refresh_interval_hours: 24,
  } });
  vi.spyOn(client, 'getLineupProfiles').mockResolvedValue({ profiles: [], last_used: null });
  const recommend = vi.spyOn(client, 'recommendBlueprint').mockResolvedValue({
    readiness: checkRfcReadiness(formatted),
    recommendation: {
      mode: 'overnight', preset: null, lineup: null, size: 'medium', reason_code: 'medium_relay',
      explanation_key: 'workflow.medium_relay', fallback: false, size_changed: null, explanation_codes: [],
      substitutions: [], flow: 'full',
    },
  });

  const container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container as unknown as HTMLElement);
  await act(async () => { root!.render(createElement(GuidedWorkbench, {
    client, apiMode: 'local', locale: 'zh', liveSnapshot: null, onFollowRun: vi.fn(),
  })); });

  const find = (className: string) => collectElements(container, (el) => el.className.split(/\s+/).includes(className))[0];
  const button = (label: string) => collectElements(container, (el) => el.tagName === 'BUTTON' && el.textContent === label)[0];
  const click = async (label: string) => {
    const target = button(label);
    expect(target, label).toBeDefined();
    expect(propsOf(target).disabled, label).not.toBe(true);
    await act(async () => { target.dispatchEvent(new Event('click', { bubbles: true, cancelable: true })); });
  };
  const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(500); });
  const formatCalls = () => fetch.mock.calls.filter(([url]) => url === '/api/rfc/format');
  const resolvePreview = () => act(async () => { finishFormat({
    rfc_markdown: formatted, readiness: checkRfcReadiness(formatted), responding_model: 'gpt-6.2-sol',
  }); });

  await settle();
  return { container, document, find, click, settle, formatCalls, resolvePreview, recommend,
    text: () => propsOf(find('rfc-step__markdown')).value,
    saved: () => session.brainstorm,
    selectWorkspace: (path: string, text: string) => { session = sessionFor(path, text); return workspaceInfo(path); } };
}

test('formats with the ready catalog and project budget, then downloads and restores the draft', async () => {
  const workbench = await mount();
  expect(workbench.container.textContent).toContain(LAUNCH_MESSAGES.zh.unsafeForOvernight);
  expect(workbench.text()).toBe(original);
  expect(workbench.recommend).not.toHaveBeenCalled();

  await workbench.click(actions.formatWithModel);
  const select = workbench.find('rfc-step__format-select');
  expect(select.options.map((option) => propsOf(option).value)).toEqual(l0Models.models.map((model) => model.spec));
  expect(propsOf(select).value).toBe(l0Models.models[2].spec);
  expect(workbench.formatCalls()).toHaveLength(0);

  const manualSpec = l0Models.models[1].spec;
  const change = propsOf(select).onChange as (event: Pick<ChangeEvent<HTMLSelectElement>, 'currentTarget'>) => void;
  await act(async () => { change({ currentTarget: { value: manualSpec } as HTMLSelectElement }); });
  await workbench.click(format.start);
  expect(workbench.formatCalls()).toEqual([['/api/rfc/format', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ markdown: original, model_spec: manualSpec, locale: 'zh' }),
    signal: expect.any(AbortSignal),
  }]]);
  expect(workbench.find('rfc-step__format-elapsed').textContent).toBe(format.elapsedSeconds(0));
  expect(workbench.find('rfc-step__preview-text')).toBeUndefined();

  await workbench.resolvePreview();
  expect(workbench.container.textContent).not.toContain('## Verification & Acceptance Criteria');
  await workbench.click(MESSAGES.zh.guided.dock.viewRaw);
  const preview = workbench.find('rfc-step__preview-text').textContent;
  expect(preview).toBe(formatted);
  expect(workbench.text()).toBe(original);
  await workbench.click(format.adopt);
  await workbench.settle();
  expect(workbench.container.textContent).toContain(LAUNCH_MESSAGES.zh.safeForOvernight);
  expect(workbench.find('rfc-step__draft-tools')).toBeUndefined();
  expect(workbench.container.textContent).not.toContain(actions.viewTemplate);
  expect(workbench.text()).toBe(preview);
  expect(workbench.saved().guided_pasted_rfc).toBe(preview);

  const createObjectURL = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:rfc-preview');
  const revokeObjectURL = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
  const document = workbench.document;
  const anchor = Object.assign(document.createElement('a'), {
    download: '', click: vi.fn(), remove: () => document.body.removeChild(anchor),
  });
  const createElement = document.createElement.bind(document);
  vi.spyOn(document, 'createElement').mockImplementation((tag) => tag === 'a' ? anchor : createElement(tag));
  await workbench.click(format.downloadMd);
  const blob = createObjectURL.mock.calls[0][0];
  if (!(blob instanceof Blob)) throw new Error('Expected a Markdown Blob');
  expect(blob.type).toBe('text/markdown;charset=utf-8');
  expect(new Uint8Array(await blob.arrayBuffer())).toEqual(new TextEncoder().encode(preview));
  expect(anchor.download).toBe('整理后的 RFC.md');
  expect(anchor.click).toHaveBeenCalledOnce();

  await workbench.click(format.restoreOriginal);
  await workbench.settle();
  expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith('blob:rfc-preview');
  expect(workbench.text()).toBe(original);
  expect(workbench.saved().guided_pasted_rfc).toBe(original);
  expect(workbench.container.textContent).toContain(LAUNCH_MESSAGES.zh.unsafeForOvernight);

  await workbench.click(paste.switchToChat);
  expect(workbench.saved().selected_l0_model).toBeNull();
  expect(workbench.find('l0-model-switcher__select').textContent).toContain('Automatic selection');
  expect(workbench.find('l0-model-switcher__current').textContent).toContain(l0Models.models[0].label);
});

test('aborts an in-flight format when the workbench selects another workspace', async () => {
  const workbench = await mount();
  await workbench.click(actions.formatWithModel);
  await workbench.click(format.start);
  const signal = workbench.formatCalls()[0][1]?.signal;
  expect(signal?.aborted).toBe(false);

  const nextDraft = '# 另一个工作区的草稿\n';
  const info = workbench.selectWorkspace('/repo-b', nextDraft);
  const session = setup!.guidedSession!;
  await act(async () => {
    session.save({ workspace_path: info.path });
    await session.flush();
  });
  expect(signal?.aborted).toBe(true);
  await act(async () => { setup!.onWorkspaceChanged!(info); });
  await workbench.resolvePreview();
  await workbench.settle();

  expect(workbench.text()).toBe(nextDraft);
  expect(workbench.saved().guided_pasted_rfc).toBe(nextDraft);
  expect(workbench.find('rfc-step__preview-text')).toBeUndefined();
  expect(workbench.formatCalls()).toHaveLength(1);
});
