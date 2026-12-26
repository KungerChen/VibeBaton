import { expect, test, vi } from 'vitest';
import { BatonApiClient, isFinalizeAccepted, type FinalizeAccepted, type FinalizeResult } from './client';

function healthyFetch() {
  return vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({ status: 'ok', version: 'test' }));
}

function jsonRequest(body: object): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

test('finalizeRun forwards background only when it is true', async () => {
  const accepted: FinalizeAccepted = { ok: true, run_id: 'r', action: 'approve', status: 'READY_FOR_FINAL_GATE',
    approval: { approval_id: 'a1', state: 'running', phase: 'integrating', started_at: 1, result_sha: 'c' } };
  const fetchImpl = healthyFetch()
    .mockResolvedValueOnce(Response.json(accepted, { status: 202 }))
    .mockResolvedValueOnce(Response.json({ ok: true }));
  const client = new BatonApiClient('', fetchImpl);
  await client.init();

  const answer = await client.finalizeRun('r', { action: 'approve', background: true, stash_dirty: true });
  expect(isFinalizeAccepted(answer)).toBe(true);
  expect(fetchImpl.mock.calls[1]).toEqual(['/api/runs/r/finalize',
    jsonRequest({ action: 'approve', note: '', stash_dirty: true, background: true })]);
  await client.finalizeRun('r', { action: 'approve', background: false });
  expect(fetchImpl.mock.calls[2]).toEqual(['/api/runs/r/finalize', jsonRequest({ action: 'approve', note: '' })]);
});

test('getRunApproval reads the approval route and answers null in demo mode', async () => {
  const fetchImpl = healthyFetch().mockResolvedValueOnce(Response.json({ run_id: 'r/1', approval: null }));
  const client = new BatonApiClient('', fetchImpl);
  await client.init();
  await expect(client.getRunApproval('r/1')).resolves.toEqual({ run_id: 'r/1', approval: null });
  expect(fetchImpl.mock.calls[1][0]).toBe('/api/runs/r%2F1/approval');

  const offline = vi.fn<typeof fetch>().mockRejectedValue(new TypeError('Offline'));
  const demo = new BatonApiClient('', offline);
  vi.spyOn(console, 'error').mockImplementation(() => {});
  await expect(demo.init()).resolves.toBe('demo');
  const calls = offline.mock.calls.length;
  await expect(demo.getRunApproval('r')).resolves.toEqual({ run_id: 'r', approval: null });
  expect(offline.mock.calls.length).toBe(calls);
});

test('a synchronous approval result is not mistaken for an accepted background approval', () => {
  const done: FinalizeResult = { ok: true, run_id: 'r', action: 'approve', status: 'COMPLETED', backup_tag: null,
    base_branch: 'main', base_head: 'm', merged_commit: 'm' };
  expect(isFinalizeAccepted(done)).toBe(false);
});
