import { describe, expect, test, vi } from 'vitest';
import { BatonApiClient, emptySceneTable, type UpgradeReply, type UpgradeSlot } from './client';

function transport() {
  const fetch = vi.fn<typeof globalThis.fetch>();
  const client = new BatonApiClient('', fetch);
  client.mode = 'local';
  function reply(data: unknown, status = 200) {
    fetch.mockResolvedValueOnce(Response.json(data, { status }));
  }
  const requests = () => fetch.mock.calls.map(([url, init]) => [
    url, init?.method, init?.body ? JSON.parse(String(init.body)) : undefined,
  ]);
  return { client, reply, requests };
}

describe('model upgrade wire contract', () => {
  test('a cache query sends only launch positions and never schedules a refresh', async () => {
    const { client, reply, requests } = transport();
    const roles = { bulk_worker: 'codex_sub' };
    const model_overrides = { bulk_worker: 'codex_sub:gpt-6.2-sol@max+fast' };
    const lineup = { roles, model_overrides, customized: true };
    const seat = { id: 'ux_copy', provider: 'codex_sub', model: 'gpt-6.2-sol@max' };
    const panelists = [{ ...seat, perspective: 'UX' }];
    const scenes = emptySceneTable();
    scenes.backend_core.review.push(model_overrides.bulk_worker);
    const snapshot: UpgradeReply = { upgrades: [], refreshing: true };
    reply(snapshot);
    expect(await client.queryModelUpgrades({ lineup, panelists, scenes })).toEqual(snapshot);
    reply({ ...snapshot, refreshing: false });
    await client.queryModelUpgrades({ lineup });
    expect(requests()).toEqual([
      ['/api/models/upgrades', 'POST', { lineup: { roles, model_overrides }, panelists: [seat], scenes }],
      ['/api/models/upgrades', 'POST', { lineup: { roles, model_overrides } }],
    ]);
  });

  test('background start and polling are independent of foreground sync', async () => {
    const { client, reply, requests } = transport();
    for (const started of [true, false]) {
      reply({ ok: true, started });
      expect(await client.refreshModelCatalogInBackground()).toEqual({ ok: true, started });
    }
    const catalog = { cache: { refreshing: false, local_refreshed_at: 42 }, models: [{ provider_listed: ['codex_sub'] }] };
    reply(catalog);
    expect(await client.getModelCatalog()).toEqual(catalog);
    reply({ ok: true, catalog });
    expect((await client.syncModelCatalog()).catalog).toEqual(catalog);
    reply({ ok: true, catalog });
    await client.syncModelCatalog(true);
    expect(requests()).toEqual([
      ['/api/models/catalog/sync', 'POST', { background: true }],
      ['/api/models/catalog/sync', 'POST', { background: true }],
      ['/api/models/catalog', 'GET', undefined],
      ['/api/models/catalog/sync', 'POST', { force: false }],
      ['/api/models/catalog/sync', 'POST', { force: true }],
    ]);
  });

  test('preview metadata, selected-slot apply and workspace-bound scene saves follow T1.1', async () => {
    const { client, reply, requests } = transport();
    const workspace = { path: '/repo', generation: 5 };
    const roles = { bulk_worker: 'codex_sub' };
    const slots: UpgradeSlot[] = [
      { kind: 'role', id: 'bulk_worker', from_spec: 'codex_sub:gpt-6.2-sol@high',
        to_spec: 'codex_sub:gpt-6.3-sol@medium', scope: 'project_role', slot_id: 'slot-a', original_fingerprint: 'fp-a' },
      { kind: 'scene', id: 'backend_core:review:0', from_spec: 'codex_sub:gpt-6.2-sol@high',
        to_spec: 'codex_sub:gpt-6.3-sol@medium', scope: 'device_scene', slot_id: 'slot-b', original_fingerprint: 'fp-b' },
    ];
    const preview: UpgradeReply = {
      workspace, workspace_generation: workspace.generation, refreshing: false,
      upgrades: [{
        fingerprint: 'model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol', provider: 'codex_sub',
        from_model: 'gpt-6.2-sol', to_model: 'gpt-6.3-sol', from_label: 'GPT-6.2 Sol', to_label: 'GPT-6.3 Sol',
        availability: 'provider_list', price_from: null, price_to: null, slots,
      }],
    };
    reply(preview);
    expect(await client.queryModelUpgrades({ lineup: { roles, model_overrides: {} }, expected_workspace: workspace }))
      .toEqual(preview);
    const applied = {
      changed: [], results: [
        { slot_id: 'slot-a', scope: 'project_role', status: 'applied' },
        { slot_id: 'slot-b', scope: 'device_scene', status: 'failed', error: 'disk' },
      ],
    };
    reply(applied);
    expect(await client.applyRoleModelUpgrades({ expected_workspace: workspace, selected_slot_ids: ['slot-a', 'slot-b'] }))
      .toEqual(applied);
    const scenes = emptySceneTable();
    reply({ state: 'on' });
    await expect(client.updateSceneMode({ state: 'on', table: scenes, expected_workspace: workspace }))
      .resolves.toMatchObject({ state: 'on' });
    expect(requests()).toEqual([
      ['/api/models/upgrades', 'POST', { lineup: { roles, model_overrides: {} }, expected_workspace: workspace }],
      ['/api/config/role-models', 'POST', { expected_workspace: workspace, selected_slot_ids: ['slot-a', 'slot-b'] }],
      ['/api/scene-mode', 'PUT', { state: 'on', table: scenes, expected_workspace: workspace }],
    ]);
  });

  test('only the project write includes a workspace, and stale writes reject', async () => {
    const { client, reply, requests } = transport();
    const fingerprints = ['model-upgrade:codex_sub:gpt-6.2-sol->gpt-6.3-sol'];
    const selection = { fingerprints, expected_workspace: { path: '/repo', generation: 3 } };
    reply({ ok: true });
    await client.dismissModelUpgrades({ fingerprints });
    for (const result of [{ changed: fingerprints }, { changed: [], skipped: 'example' }]) {
      reply(result);
      expect(await client.applyRoleModelUpgrades(selection)).toEqual(result);
    }
    reply({ error: 'stale', code: 'WORKSPACE_CHANGED' }, 409);
    await expect(client.applyRoleModelUpgrades(selection)).rejects.toMatchObject({
      status: 409, data: { code: 'WORKSPACE_CHANGED' },
    });
    expect(requests()).toEqual([
      ['/api/models/upgrades/dismiss', 'POST', { fingerprints }],
      ...Array(3).fill(['/api/config/role-models', 'POST', selection]),
    ]);
  });
});
