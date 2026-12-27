import { act } from 'react';
import { afterEach, expect, test, vi } from 'vitest';
import { BatonApiClient } from '../../api/client';
import type { RecoveryPlan } from '../../api/recovery';
import { collectElements, mount, propsOf, unmountAll, type TestElement } from '../../testSupport/reactDom';
import RecoveryDialog from './RecoveryDialog';
import { recoveryInstruction } from './recoveryCopy';

const workspace = { path: '/repo', generation: 3 };
const plan: RecoveryPlan = {
  plan_id: 'p1', run_id: 'r/1', state: 'ready', action: 'milestone', can_execute: true,
  problem: 'M1 failed', preserved: '6 tasks', next_step: 'Verify M1', authorization: 'Existing grant',
  paths: ['tests/a.ts'], evidence: ['exit=1'], cost: null,
};
afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function mountDialog(remote = false, response = Response.json(plan), locale: 'en' | 'zh' = remote ? 'en' : 'zh', diagnosis = false) {
  let trigger!: TestElement;
  let root!: Awaited<ReturnType<typeof mount>>['root'];
  const send = vi.fn<typeof fetch>().mockResolvedValueOnce(response);
  const client = new BatonApiClient('', send, workspace);
  client.mode = 'local';
  if (remote) client.remoteAuthInfo = { enabled: true, is_remote: true, allow_remote_finalize: false, allow_remote_launch: false };
  const close = () => root.render(null);
  const element = (eventId: number | null = 1) => (
    <RecoveryDialog runId={plan.run_id} locale={locale} busy={false} client={client}
      readingRun={eventId === null} disabled={eventId === null}
      diagnosis={diagnosis ? { client, refreshKey: eventId ?? undefined, onRetried: vi.fn() } : undefined}
      detail="raw" onRetry={vi.fn()} onLater={close} />
  );
  const { doc, container: host, root: mountedRoot, render } = await mount(element(), {
    setup: ({ doc }) => {
      trigger = doc.createElement('button');
      doc.body.appendChild(trigger);
      trigger.focus();
    },
  });
  root = mountedRoot;
  const open = (eventId?: number | null) => render(element(eventId));
  const find = (text: string) => collectElements(host, el => el.textContent === text && el.tagName === 'BUTTON')[0];
  const click = (text: string) => (propsOf(find(text)).onClick as () => void)();
  return { host, send, open, document: doc, trigger, find, click };
}

test('submits only the displayed plan once and reads progress on reopening without replay', async () => {
  vi.useFakeTimers();
  const { host, send, open, document, trigger, find, click } = await mountDialog();
  expect(document.activeElement).toBe(find('稍后处理'));
  for (const field of ['M1 failed', '6 tasks', 'Verify M1', 'Existing grant', 'tests/a.ts', 'exit=1', '未知']) {
    expect(host.textContent).toContain(field);
  }
  send.mockResolvedValueOnce(Response.json({ ...plan, state: 'accepted' }, { status: 202 }));
  await act(async () => { click('修复并继续'); click('修复并继续'); });
  const path = '/api/runs/r%2F1/recovery?' + new URLSearchParams({ expected_workspace: JSON.stringify(workspace) });
  expect(send.mock.calls).toEqual([
    [path, { method: 'GET', cache: 'no-store' }],
    ['/api/runs/r%2F1/recovery', expect.objectContaining({ method: 'POST', body: JSON.stringify({ plan_id: 'p1', expected_workspace: workspace }) })],
  ]);
  expect(host.textContent).toContain('已受理');
  expect(host.textContent).not.toContain('已重新派发');
  await act(async () => click('稍后处理'));
  expect(document.activeElement).toBe(trigger);
  send.mockResolvedValueOnce(Response.json({ ...plan, state: 'waiting' }))
    .mockResolvedValueOnce(Response.json({ ...plan, state: 'resumed' }));
  await open();
  expect(host.textContent).toContain('等待中');
  expect(find('修复并继续').hasAttribute('disabled')).toBe(true);
  await act(async () => vi.advanceTimersByTimeAsync(2000));
  expect(host.textContent).toContain('已重新派发');
  expect(send.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
  const dialog = collectElements(host, el => el.tagName === 'DIALOG')[0];
  expect(dialog.open).toBe(true);
  await act(async () => dialog.dispatchEvent(new Event('cancel', { cancelable: true })));
  expect(host.textContent).toBe('');
});

test('conflict refreshes without approving a new request', async () => {
  const { send, host, click } = await mountDialog();
  send.mockResolvedValueOnce(Response.json({}, { status: 409 }))
    .mockResolvedValueOnce(Response.json({ ...plan, plan_id: 'p2', state: 'blocked', action: 'manual', next_step: 'Review scope' }));
  await act(async () => click('修复并继续'));
  expect(host.textContent).toContain('Review scope');
  // 不能自动修时不留灰按钮，直接展开处理办法。
  expect(collectElements(host, el => el.className.includes('context-drawer__actions'))[0].textContent).not.toContain('修复并继续');
  expect(host.textContent).toContain('选一种处理办法');
  expect(send).toHaveBeenCalledTimes(3);
});

test('blocked launch reads the new resume plan without posting again', async () => {
  const { send, host, find, click } = await mountDialog();
  send.mockResolvedValueOnce(Response.json({ ...plan, state: 'blocked', can_execute: false }))
    .mockResolvedValueOnce(Response.json({ ...plan, plan_id: 'resume-1', action: 'resume', next_step: 'Resume accepted work' }));
  await act(async () => click('修复并继续'));
  expect(host.textContent).toContain('Resume accepted work');
  expect(host.textContent).not.toContain('已重新派发');
  expect(find('修复并继续').hasAttribute('disabled')).toBe(false);
  expect(send.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
});

test('workspace mismatch never exposes a legacy retry', async () => {
  const { send, host, find, click } = await mountDialog();
  send.mockResolvedValueOnce(Response.json({ code: 'WORKSPACE_CHANGED' }, { status: 409 }));
  await act(async () => click('修复并继续'));
  expect(host.textContent).toContain('原工作区');
  expect(host.textContent).not.toContain('进阶操作');
  expect(find('修复并继续').hasAttribute('disabled')).toBe(true);
  expect(send).toHaveBeenCalledTimes(2);
});

test('an older service exposes explicit controls only after expanding, with just one primary', async () => {
  const { host, send, find } = await mountDialog(false, Response.json({}, { status: 404 }));
  const advanced = collectElements(host, el => el.tagName === 'DETAILS')[0];
  expect(host.textContent).not.toContain('raw');
  await act(async () => { advanced.open = true; advanced.dispatchEvent(new Event('toggle')); });
  expect(host.textContent).toContain('raw');
  expect(find('修复并继续').hasAttribute('disabled')).toBe(true);
  expect(collectElements(host, el => el.getAttribute('data-primary') === 'true')).toHaveLength(1);
  expect(collectElements(host, el => el.getAttribute('data-action') === 'retry')).toHaveLength(1);
  expect(send).toHaveBeenCalledTimes(1);
});

async function openModelRetry() {
  const view = await mountDialog(false, Response.json(plan), 'en', true);
  const { host, send } = view;
  const toggle = (open: boolean) => act(async () => {
    const advanced = collectElements(host, el => el.tagName === 'DETAILS')[1];
    advanced.open = open;
    advanced.dispatchEvent(new Event('toggle'));
  });
  const action = (name: string) => collectElements(host, el => el.getAttribute('data-action') === name)[0];
  const note = () => collectElements(host, el => el.tagName === 'TEXTAREA' && el.className.includes('run-decision__note'))[0];
  expect(send).toHaveBeenCalledTimes(1);
  send.mockImplementation(async input => String(input).includes('/handoff?') ? Response.json({
    run_id: plan.run_id, handoff: null, failed_models: [],
    retry_models: [{ provider: 'codex_sub', model: 'second', label: 'Second', family: 'GPT', efforts: ['medium'], default_effort: 'medium' }],
  }) : String(input).includes('/recovery?') ? Response.json(plan) : Response.json({}, { status: 404 }));
  await toggle(true);
  await act(async () => { (propsOf(action('open_retry_with_model')).onClick as () => void)(); });
  await act(async () => { (propsOf(note()).onChange as (event: unknown) => void)({ currentTarget: { value: 'Keep this instruction' } }); });
  return { ...view, toggle, action, note };
}

test('folding advanced options preserves the retry draft until the dialog closes', async () => {
  const { send, toggle, note, click, open, action } = await openModelRetry();
  await toggle(false);
  await toggle(true);
  expect(note() && propsOf(note()).value).toBe('Keep this instruction');
  expect(send).toHaveBeenCalledTimes(3);
  await act(async () => click('Later'));
  send.mockResolvedValueOnce(Response.json(plan));
  await open();
  expect(note()).toBeUndefined();
  expect(action('open_retry_with_model')).toBeUndefined();
  await toggle(true);
  expect(action('open_retry_with_model')).toBeDefined();
  expect(note()).toBeUndefined();
});

test('a temporary gap preserves the draft and only a new event refreshes its recovery plan', async () => {
  const { send, action, find, note, open } = await openModelRetry();
  const submit = () => action('submit_retry_with_model');
  await open(2);
  expect(send).toHaveBeenCalledTimes(6); // plan, diagnosis and handoff, for each of two events
  await open(null);
  expect(submit().hasAttribute('disabled')).toBe(true);
  expect(find('Repair and continue').hasAttribute('disabled')).toBe(true);
  await act(async () => { (propsOf(submit()).onClick as () => void)(); });
  expect(send).toHaveBeenCalledTimes(6);
  await open(2);
  expect(submit().hasAttribute('disabled')).toBe(false);
  expect(propsOf(note()).value).toBe('Keep this instruction');
  expect(send).toHaveBeenCalledTimes(6);

  let finish!: (response: Response) => void;
  send.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  await act(async () => { (propsOf(submit()).onClick as () => void)(); });
  await open(3);
  await act(async () => { finish(Response.json({}, { status: 503 })); });
  expect(send.mock.calls.filter(([url]) => String(url).includes('/recovery?'))).toHaveLength(3);
  expect(propsOf(note()).value).toBe('Keep this instruction');
});

test('a failed plan read preserves the draft and refresh checks the available models again', async () => {
  const { send, open, note, action, click, host } = await openModelRetry();
  const fallback = send.getMockImplementation()!;
  let online = false;
  let release!: () => void;
  const checkingModels = new Promise<void>(resolve => { release = resolve; });
  send.mockImplementation(async (input, init) => {
    if (String(input).includes('/recovery?')) return online
      ? Response.json({ ...plan, plan_id: 'p2', problem: 'Updated failure' }) : Response.json({}, { status: 503 });
    if (online && String(input).includes('/handoff?')) {
      await checkingModels;
      return Response.json({
        run_id: plan.run_id, handoff: null, failed_models: [],
        retry_models: [{ provider: 'gemini_sub', model: 'third', label: 'Third', family: 'Gemini', efforts: [], default_effort: '' }],
      });
    }
    return fallback(input, init);
  });
  await open(2);
  expect(host.textContent).toContain('Unable to confirm');
  expect(action('submit_retry_with_model')?.hasAttribute('disabled')).toBe(true);
  online = true;
  await act(async () => click('Refresh plan'));
  expect(host.textContent).toContain('Updated failure');
  expect(action('submit_retry_with_model').hasAttribute('disabled')).toBe(true);
  await act(async () => { release(); });
  expect(propsOf(note()).value).toBe('Keep this instruction');
  expect(action('submit_retry_with_model').hasAttribute('disabled')).toBe(true);
  expect(send.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(false);
});

test.each(['submit_retry_with_model', 'retry', 'recovery'])('only %s submits while a recovery action is pending', async (first) => {
  const { send, action, find, note } = await openModelRetry();
  let finish!: (response: Response) => void;
  send.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  const button = (id: string) => id === 'recovery' ? find('Repair and continue') : action(id);
  const options = ['submit_retry_with_model', 'retry', 'recovery'];
  const controls = [first, ...options.filter(id => id !== first)].map(id => propsOf(button(id)).onClick as () => void);
  const writes = () => send.mock.calls.filter(([, init]) => init?.method === 'POST');
  await act(async () => { controls.forEach(click => click()); });
  expect(writes()).toHaveLength(1);
  expect(writes()[0][0]).toContain(first === 'recovery' ? '/recovery' : '/retry');
  for (const id of options) expect(button(id).hasAttribute('disabled')).toBe(true);
  await act(async () => { finish(first === 'recovery' ? Response.json(plan) : Response.json({}, { status: 503 })); });
  for (const id of options) expect(button(id).hasAttribute('disabled')).toBe(false);
  expect(propsOf(note()).value).toBe('Keep this instruction');
  await act(async () => { (propsOf(button('submit_retry_with_model')).onClick as () => void)(); });
  expect(writes()).toHaveLength(2);
  expect(JSON.parse(String(writes()[1][1]!.body))).toMatchObject({ note: 'Keep this instruction', retry_model: 'codex_sub:second@medium' });
});

test('remote recovery is read-only and links to the desktop failure', async () => {
  const { host, find } = await mountDialog(true);
  expect(find('Repair and continue')).toBeUndefined();
  expect(host.textContent).not.toContain('Advanced options');
  expect(collectElements(host, el => el.tagName === 'A')[0].getAttribute('href')).toBe('#/run/r%2F1/build?panel=failure');
});

test('shows recovery permissions and the next action in English without translating raw evidence', async () => {
  const raw = '沿用原运行授权、额度和验收要求。';
  const { host } = await mountDialog(true, Response.json({
    ...plan, action: 'diagnose', authorization: raw, preserved: '保留 6 个已通过任务和原提交。',
    next_step: '只读诊断，按已有授权重试失败任务并验证。', cost: '已报告累计 USD 0.125', evidence: [raw],
  }));
  const fields = collectElements(host, el => el.tagName === 'DD').map(el => el.textContent);
  expect(fields).toEqual(['M1 failed', 'Keep the original commits and 6 completed tasks.',
    'Run a read-only diagnosis, then retry and verify failed tasks with existing permissions.',
    'The original permissions, usage limits and sign-off requirements still apply.']);
  expect(host.textContent).toContain('Reported total USD 0.125');
  expect(collectElements(host, el => el.tagName === 'PRE').map(el => el.textContent)).toContain(raw);
});

test('shows a milestone failure and requests its diagnosis in the selected language', async () => {
  const { host, send, click } = await mountDialog(false, Response.json({
    ...plan, problem: 'M1 验收未通过', preserved: '保留 6 项已通过任务及原提交',
    next_step: '在隔离副本复现、修复并定向验证，再回到 M1 验收。', authorization: '仅限已授权的问题、文件和操作',
  }), 'en');
  expect(host.textContent).toContain('M1 failed acceptance');
  expect(host.textContent).not.toMatch(/\p{Script=Han}/u);
  send.mockResolvedValueOnce(Response.json({ ...plan, state: 'accepted' }));
  await act(async () => click('Repair and continue'));
  expect(send.mock.calls[1][1]?.headers).toMatchObject({ 'X-Baton-Locale': 'en' });
  expect(JSON.parse(String(send.mock.calls[1][1]?.body))).toEqual({ plan_id: 'p1', expected_workspace: workspace });
});

test('English covers the fixed recovery instructions emitted by Studio', async () => {
  const { readFileSync } = await vi.importActual<{ readFileSync(file: URL, encoding: 'utf8'): string }>('node:fs');
  const source = (name: string) => readFileSync(new URL('../../../../src/vibebaton/' + name + '.py', import.meta.url), 'utf8');
  const service = source('web_recovery');
  const milestone = source('milestone_recovery');
  const phrases = [...(service + milestone).matchAll(/(?:return show\(|next_step=|authorization=)"([^"]+)"/g),
    ...milestone.slice(milestone.indexOf('def _authority('), milestone.indexOf('def _current(')).matchAll(/"([^"\n]*。)"/g)];
  expect(phrases.length).toBeGreaterThan(30);
  for (const [, instruction] of phrases) {
    const sample = instruction.replace('{issue.id}', 'B001').replace('{op}', 'modify').replace('{path}', 'a b.py');
    expect(recoveryInstruction(sample, 'zh')).toBe(sample);
    expect(recoveryInstruction(sample, 'en'), sample).not.toMatch(/\p{Script=Han}/u);
  }
  expect(recoveryInstruction('请为 B001 单独授权 modify src/用户 a.py。', 'en')).toContain('modify on src/用户 a.py');
  expect(recoveryInstruction('在隔离副本复现、修复并定向验证，再回到 M1 验收。', 'en')).toContain('recheck M1');
  expect(recoveryInstruction('保留 1 项已通过任务及原提交', 'en')).toContain('1 completed task.');
  expect(recoveryInstruction('未知原文', 'en')).toBe('未知原文');
});

test('clearing client discards a loaded plan and ignores an in-flight recovery response', async () => {
  const sendA = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json(plan));
  const clientA = new BatonApiClient('', sendA, workspace);
  clientA.mode = 'local';
  const renderDialog = (client: BatonApiClient | null, extra?: { busy?: boolean; readingRun?: boolean }) => (
    <RecoveryDialog runId={plan.run_id} locale="en" busy={extra?.busy ?? false} readingRun={extra?.readingRun}
      client={client} detail="raw" onRetry={vi.fn()} onLater={vi.fn()} />
  );
  const { container: host, render } = await mount(renderDialog(clientA));
  expect(host.textContent).toContain('M1 failed');

  await render(renderDialog(null));
  expect(host.textContent).toContain('Return to the original workspace');
  expect(host.textContent).not.toContain('M1 failed');
  expect(collectElements(host, el => el.tagName === 'DL')).toHaveLength(0);

  let settle!: (response: Response) => void;
  const sendB = vi.fn<typeof fetch>().mockImplementationOnce(() => new Promise(resolve => { settle = resolve; }));
  const clientB = new BatonApiClient('', sendB, workspace);
  clientB.mode = 'local';
  await render(renderDialog(clientB));
  expect(sendB).toHaveBeenCalledOnce();
  await render(renderDialog(null));
  await act(async () => { settle(Response.json({ ...plan, problem: 'Late stale plan' })); });
  expect(host.textContent).not.toContain('Late stale plan');
  expect(collectElements(host, el => el.tagName === 'DL')).toHaveLength(0);
});

test('refresh button stays enabled on unavailable notice when idle and disables while busy', async () => {
  const send = vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({}, { status: 503 }));
  const client = new BatonApiClient('', send, workspace);
  client.mode = 'local';
  const renderDialog = (busy: boolean, readingRun = false) => (
    <RecoveryDialog runId={plan.run_id} locale="en" busy={busy} readingRun={readingRun}
      client={client} detail="raw" onRetry={vi.fn()} onLater={vi.fn()} />
  );
  const { container: host, render } = await mount(renderDialog(false));
  const refreshBtn = () => collectElements(host, el => el.tagName === 'BUTTON' && el.textContent === 'Refresh plan')[0];
  expect(refreshBtn()).toBeDefined();
  expect(refreshBtn().hasAttribute('disabled')).toBe(false);

  await render(renderDialog(true));
  expect(refreshBtn().hasAttribute('disabled')).toBe(true);

  await render(renderDialog(false, true));
  expect(refreshBtn().hasAttribute('disabled')).toBe(true);
});
