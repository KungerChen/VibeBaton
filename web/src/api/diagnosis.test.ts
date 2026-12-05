import { expect, test, vi } from 'vitest';
import { ApiError, BatonApiClient } from './client';
import type { RunDiagnosisResponse } from './diagnosis';

function healthyFetch() {
  return vi.fn<typeof fetch>().mockResolvedValueOnce(Response.json({ status: 'ok', version: 'test' }));
}

function jsonRequest(method: 'POST', body: object): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

const STYLE = { tone: 'friendly', clarity: 'technical', structure: 'compact' } as const;

test('a retry without fields posts the same empty body as before', async () => {
  const fetchImpl = healthyFetch()
    .mockResolvedValueOnce(Response.json({ run_id: 'r/1', status: 'RUNNING', retried_tasks: ['T1'] }))
    .mockResolvedValueOnce(Response.json({ run_id: 'r/1', status: 'RUNNING', retried_tasks: ['T1'] }));
  const client = new BatonApiClient('', fetchImpl);
  await client.init();
  await client.retryRun('r/1');
  await client.retryRun('r/1', undefined);
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/runs/r%2F1/retry', jsonRequest('POST', {})],
    ['/api/runs/r%2F1/retry', jsonRequest('POST', {})],
  ]);
});

test('a diagnosis-driven retry sends the optional fields and returns what was applied', async () => {
  const applied = { scope_extension_event_id: 41, gate_timeout_event_id: null, note: 'Update the pinned keys.' };
  const fetchImpl = healthyFetch()
    .mockResolvedValueOnce(Response.json({ run_id: 'r1', status: 'RUNNING', retried_tasks: ['M1-T02'], applied }));
  const client = new BatonApiClient('', fetchImpl);
  await client.init();
  const body = {
    diagnosis_id: 'd1', idempotency_key: 'key-1', note: 'Update the pinned keys.', note_source: 'diagnosis' as const,
    scope_extension: { task_id: 'M1-T02', add_paths: ['tests/test_web_server.py'] },
  };
  await expect(client.retryRun('r1', body)).resolves.toMatchObject({ applied });
  expect(fetchImpl.mock.calls[1]).toEqual(['/api/runs/r1/retry', jsonRequest('POST', body)]);
});

test('reads the diagnosis, starts one with the locale and style, and sends a chat turn', async () => {
  const diagnosis = { facts: {}, signals: {}, diagnoses: [], current_id: null, report_markdown: null, chat: [] } as unknown as RunDiagnosisResponse;
  const fetchImpl = healthyFetch()
    .mockResolvedValueOnce(Response.json(diagnosis))
    .mockResolvedValueOnce(Response.json({ diagnosis_id: 'd2', status: 'running' }, { status: 202 }))
    .mockResolvedValueOnce(Response.json({ reply: 'It is the pinned key set.', turn: 1, responding_model: 'agy_sub:g@medium', facts_at: 5 }));
  const client = new BatonApiClient('', fetchImpl);
  await client.init();
  await expect(client.getRunDiagnosis('r 1')).resolves.toEqual(diagnosis);
  await expect(client.startRunDiagnosis('r 1', { model: 'agy_sub:g@medium', locale: 'zh', expression_style: STYLE }))
    .resolves.toEqual({ diagnosis_id: 'd2', status: 'running' });
  await expect(client.sendDiagnosisChat('r 1', { diagnosis_id: 'd2', message: 'Why?', locale: 'en', expression_style: STYLE }))
    .resolves.toMatchObject({ reply: 'It is the pinned key set.', turn: 1 });
  expect(fetchImpl.mock.calls.slice(1)).toEqual([
    ['/api/runs/r%201/diagnosis', { method: 'GET' }],
    ['/api/runs/r%201/diagnosis', jsonRequest('POST', { model: 'agy_sub:g@medium', locale: 'zh', expression_style: STYLE })],
    ['/api/runs/r%201/diagnosis/chat', jsonRequest('POST', { diagnosis_id: 'd2', message: 'Why?', locale: 'en', expression_style: STYLE })],
  ]);
});

test('a conflict keeps its code for the Studio to explain', async () => {
  const fetchImpl = healthyFetch()
    .mockResolvedValueOnce(Response.json({ error: 'stale', code: 'DIAGNOSIS_STALE' }, { status: 409 }));
  const client = new BatonApiClient('', fetchImpl);
  await client.init();
  const failure = await client.sendDiagnosisChat('r1', { diagnosis_id: 'd1', message: 'Hi', locale: 'en' }).catch((error: unknown) => error);
  expect(failure).toBeInstanceOf(ApiError);
  expect((failure as ApiError).code).toBe('DIAGNOSIS_STALE');
});
