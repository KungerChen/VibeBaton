import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, expect, test, vi } from 'vitest';
import { BatonApiClient } from '../../api/client';
import type { RecoveryPlan } from '../../api/recovery';
import { collectElements, propsOf, TestDocument } from '../../testSupport/reactDom';
import RecoveryDialog from './RecoveryDialog';
import { recoveryInstruction } from './recoveryCopy';

const workspace = { path: '/repo', generation: 3 };
const plan: RecoveryPlan = {
  plan_id: 'p1', run_id: 'r/1', state: 'ready', action: 'milestone', can_execute: true,
  problem: 'M1 failed', preserved: '6 tasks', next_step: 'Verify M1', authorization: 'Existing grant',
  paths: ['tests/a.ts'], evidence: ['exit=1'], cost: null,
};
let root: Root;
afterEach(async () => {
  await act(async () => root.unmount());
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function mount(remote = false, response = Response.json(plan), locale: 'en' | 'zh' = remote ? 'en' : 'zh') {
  const document = new TestDocument();
  vi.stubGlobal('document', document);
  vi.stubGlobal('window', document.defaultView);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  const host = document.body.appendChild(document.createElement('div'));
  const trigger = document.createElement('button');
  document.body.appendChild(trigger);
  trigger.focus();
  root = createRoot(host as unknown as HTMLElement);
  const send = vi.fn<typeof fetch>().mockResolvedValueOnce(response);
  const client = new BatonApiClient('', send, workspace);
  client.mode = 'local';
  if (remote) client.remoteAuthInfo = { enabled: true, is_remote: true, allow_remote_finalize: false };
  const close = () => root.render(null);
  const open = () => act(async () => root.render(
    <RecoveryDialog runId={plan.run_id} locale={locale} busy={false} client={client}
      detail="raw" onRetry={vi.fn()} onLater={close} />,
  ));
  await open();
  const find = (text: string) => collectElements(host, el => el.textContent === text && el.tagName === 'BUTTON')[0];
  const click = (text: string) => (propsOf(find(text)).onClick as () => void)();
  return { host, send, open, document, trigger, find, click };
}

test('submits only the displayed plan once and reads progress on reopening without replay', async () => {
  vi.useFakeTimers();
  const { host, send, open, document, trigger, find, click } = await mount();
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
  const { send, host, click } = await mount();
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
  const { send, host, find, click } = await mount();
  send.mockResolvedValueOnce(Response.json({ ...plan, state: 'blocked', can_execute: false }))
    .mockResolvedValueOnce(Response.json({ ...plan, plan_id: 'resume-1', action: 'resume', next_step: 'Resume accepted work' }));
  await act(async () => click('修复并继续'));
  expect(host.textContent).toContain('Resume accepted work');
  expect(host.textContent).not.toContain('已重新派发');
  expect(find('修复并继续').hasAttribute('disabled')).toBe(false);
  expect(send.mock.calls.filter(([, init]) => init?.method === 'POST')).toHaveLength(1);
});

test('workspace mismatch never exposes a legacy retry', async () => {
  const { send, host, find, click } = await mount();
  send.mockResolvedValueOnce(Response.json({ code: 'WORKSPACE_CHANGED' }, { status: 409 }));
  await act(async () => click('修复并继续'));
  expect(host.textContent).toContain('原工作区');
  expect(host.textContent).not.toContain('进阶操作');
  expect(find('修复并继续').hasAttribute('disabled')).toBe(true);
  expect(send).toHaveBeenCalledTimes(2);
});

test('an older service exposes explicit controls only after expanding, with just one primary', async () => {
  const { host, send, find } = await mount(false, Response.json({}, { status: 404 }));
  const advanced = collectElements(host, el => el.tagName === 'DETAILS')[0];
  expect(host.textContent).not.toContain('raw');
  await act(async () => { advanced.open = true; advanced.dispatchEvent(new Event('toggle')); });
  expect(host.textContent).toContain('raw');
  expect(find('修复并继续').hasAttribute('disabled')).toBe(true);
  expect(collectElements(host, el => el.getAttribute('data-primary') === 'true')).toHaveLength(1);
  expect(collectElements(host, el => el.getAttribute('data-action') === 'retry')).toHaveLength(1);
  expect(send).toHaveBeenCalledTimes(1);
});

test('remote recovery is read-only and links to the desktop failure', async () => {
  const { host, find } = await mount(true);
  expect(find('Repair and continue')).toBeUndefined();
  expect(host.textContent).not.toContain('Advanced options');
  expect(collectElements(host, el => el.tagName === 'A')[0].getAttribute('href')).toBe('#/run/r%2F1/build?panel=failure');
});

test('shows recovery permissions and the next action in English without translating raw evidence', async () => {
  const raw = '沿用原运行授权、额度和验收要求。';
  const { host } = await mount(true, Response.json({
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
  const { host, send, click } = await mount(false, Response.json({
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
