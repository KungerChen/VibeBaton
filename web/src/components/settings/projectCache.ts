import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import type { BatonApiClient, LineupProfilesResponse, ModelCatalogResponse, RolesConfigResponse,
  UpdateWorktreePresetsInput, WorkspaceInfo, WorktreePresetsResponse } from '../../api/client';
import { isWorkspaceIdentity, subscribeWorkspaceChanged, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import type { DiagnosisConfigResponse } from '../../api/diagnosis';
import type { PricingStatusResponse } from '../../types/graph';

interface ProjectSettingsData {
  /** Keep the approval policy in the same snapshot as the other project defaults. */
  rolesConfig: RolesConfigResponse;
  modelCatalog: ModelCatalogResponse;
  lineupProfiles: LineupProfilesResponse;
  pricing: PricingStatusResponse;
  diagnosisConfig: DiagnosisConfigResponse;
  worktreePresets: WorktreePresetsResponse;
}

interface ProjectSettingsCache {
  data: Partial<ProjectSettingsData>;
  presetListeners: Set<() => void>;
  /** Preset requests are numbered as they start; those up to presetsPublished can no longer publish. */
  presetRequest: number;
  presetsPublished: number;
  savingPresets?: Promise<WorktreePresetsResponse>;
  pending: Partial<Record<keyof ProjectSettingsData, Promise<void>>>;
}

const projectCaches = new WeakMap<object, ProjectSettingsCache>();

function cacheFor(client: object): ProjectSettingsCache {
  let cache = projectCaches.get(client);
  if (!cache) {
    cache = { data: {}, pending: {}, presetListeners: new Set(), presetRequest: 0, presetsPublished: 0 };
    projectCaches.set(client, cache);
  }
  return cache;
}

export function readProjectCache(client: object): Readonly<Partial<ProjectSettingsData>> {
  return cacheFor(client).data;
}

export function refreshProjectCache<K extends keyof ProjectSettingsData>(
  client: object, key: K, fetch: () => Promise<ProjectSettingsData[K]>,
): Promise<void> {
  const { data, pending } = cacheFor(client);
  const inFlight = pending[key];
  if (inFlight) return inFlight;

  const request = Promise.resolve().then(fetch).then((value) => {
    if (pending[key] === request) writeProjectCache(client, data, key, value);
  }).finally(() => {
    if (pending[key] === request) delete pending[key];
  });
  pending[key] = request;
  return request;
}

export function writeProjectCache<K extends keyof ProjectSettingsData>(
  client: object, snapshot: Readonly<Partial<ProjectSettingsData>>, key: K, value: ProjectSettingsData[K] | undefined,
): boolean {
  const cache = projectCaches.get(client);
  if (!cache || cache.data !== snapshot) return false;
  // A GET started before a save or invalidation must not put the old response back.
  delete cache.pending[key];
  cache.data[key] = value;
  if (key === 'worktreePresets') cache.presetListeners.forEach(notify => notify());
  return true;
}

export function clearProjectCache(client: object) {
  projectCaches.delete(client);
}

type PresetClient = Partial<Pick<BatonApiClient, 'getWorktreePresets' | 'updateWorktreePresets'>>;

function matchesProject(data: WorktreePresetsResponse, expected?: WorkspaceInfo | WorkspaceIdentity) {
  return !expected || (expected.path === data.workspace.path
    && (expected.generation === undefined || expected.generation === data.workspace.generation));
}

function presets(raw: WorktreePresetsResponse, expected?: WorkspaceInfo | WorkspaceIdentity) {
  if (!raw || !isWorkspaceIdentity(raw.workspace) || !Array.isArray(raw.shared_dirs) || !Array.isArray(raw.copy_files)
    || !matchesProject(raw, expected)) throw new Error('Invalid workspace preset response');
  return {
    ...raw,
    effective_shared_dirs: Array.isArray(raw.effective_shared_dirs) ? raw.effective_shared_dirs : [],
    candidates: {
      shared_dirs: Array.isArray(raw.candidates?.shared_dirs) ? raw.candidates.shared_dirs : [],
      copy_files: Array.isArray(raw.candidates?.copy_files) ? raw.candidates.copy_files : [],
    },
    missing_shared_dirs: Array.isArray(raw.missing_shared_dirs) ? raw.missing_shared_dirs : [],
    missing_copy_files: Array.isArray(raw.missing_copy_files) ? raw.missing_copy_files : [],
    editable_venv_warnings: Array.isArray(raw.editable_venv_warnings) ? raw.editable_venv_warnings : [],
  };
}

const fields = ['shared_dirs', 'copy_files'] as const;

export function hasPresetSuggestions(data?: WorktreePresetsResponse, draft?: UpdateWorktreePresetsInput) {
  return data && fields.some(key => data.candidates[key].some(item => !data.explicit || !(draft ?? data)[key].includes(item)));
}

/** Views can overlap or close early. Any valid result reaches the cache unless a newer one is already there. */
export function useWorktreePresets(client: PresetClient, workspace?: WorkspaceInfo | null, attempt = 0) {
  const cache = cacheFor(client);
  const [failed, setFailed] = useState(false);
  const enabled = workspace !== null && typeof client.getWorktreePresets === 'function';
  const round = useMemo(() => ({ active: false }), [cache, enabled, workspace?.path, workspace?.generation, attempt]);
  const [pending, setPending] = useState<typeof round>();
  const read = () => readProjectCache(client).worktreePresets;
  const cached = useSyncExternalStore(listener => {
    cache.presetListeners.add(listener);
    return () => cache.presetListeners.delete(listener);
  }, read, read);
  const data = enabled && cached && matchesProject(cached, workspace) ? cached : undefined;

  const isCurrent = (request: number) => cache === projectCaches.get(client) && request > cache.presetsPublished;
  function publish(request: number, value: WorktreePresetsResponse, supersedes = request) {
    if (!isCurrent(request)) return false;
    cache.presetsPublished = supersedes;
    return writeProjectCache(client, cache.data, 'worktreePresets', value);
  }

  useEffect(() => {
    if (!enabled) return;
    round.active = true;
    const stop = subscribeWorkspaceChanged(() => {
      round.active = false;
      cache.presetsPublished = cache.presetRequest;
      delete cache.savingPresets;
    });
    const expected = workspace ?? cache.data.worktreePresets?.workspace;
    const request = ++cache.presetRequest;
    setFailed(false);
    void (async () => {
      const result = presets(await client.getWorktreePresets!(), expected);
      // A successful save supersedes this read; a failed one does not.
      await cache.savingPresets?.catch(() => {});
      publish(request, result);
    })().catch(() => { if (round.active) setFailed(true); });
    return () => {
      round.active = false;
      stop();
    };
  }, [round]);

  async function save(apply: boolean, draft: UpdateWorktreePresetsInput | undefined = data, base = data) {
    if (pending === round || !base || !draft || !data || !round.active || cache !== projectCaches.get(client)
      || read() !== data || cache.savingPresets || !client.updateWorktreePresets) return false;
    const request = ++cache.presetRequest;
    let saving: Promise<WorktreePresetsResponse> | undefined;
    setPending(round);
    try {
      let input = draft;
      if (apply) {
        const latest = presets(await client.getWorktreePresets!(), data.workspace);
        if (!round.active || !isCurrent(request) || cache.savingPresets) return false;
        // Keep new hand-written paths. Do not resurrect old entries or accept unseen candidates.
        const merge = (key: keyof UpdateWorktreePresetsInput) => [...new Set([
          ...latest[key].filter(item => !base[key].includes(item) || draft[key].includes(item)),
          ...draft[key].filter(item => !base[key].includes(item)),
          ...data.candidates[key].filter(item => !base[key].includes(item) && latest.candidates[key].includes(item)),
        ])];
        input = { shared_dirs: merge('shared_dirs'), copy_files: merge('copy_files') };
        if (fields.every(key => JSON.stringify(input[key]) === JSON.stringify(latest[key]))) {
          return publish(request, latest) && round.active;
        }
      }
      saving = cache.savingPresets = client.updateWorktreePresets(input, data.workspace);
      const updated = presets(await saving, data.workspace);
      return publish(request, updated, cache.presetRequest) && round.active;
    } catch (error) {
      if (round.active && isCurrent(request)) throw error;
      return false;
    } finally {
      if (saving && cache.savingPresets === saving) delete cache.savingPresets;
      if (round.active) setPending(undefined);
    }
  }
  return { data, failed, saving: pending === round, save };
}

function invalidate(client: object, key: keyof ProjectSettingsData): void {
  const { data, pending } = cacheFor(client);
  delete data[key];
  delete pending[key];
}

export const invalidateProjectRoles = (client: object) => invalidate(client, 'rolesConfig');
export const invalidateProjectModelCatalog = (client: object) => invalidate(client, 'modelCatalog');

export function warmProjectCache(client: BatonApiClient) {
  const cached = readProjectCache(client);
  if (!cached.rolesConfig) void refreshProjectCache(client, 'rolesConfig', () => client.getRolesConfig()).catch(() => {});
  if (!cached.modelCatalog) void refreshProjectCache(client, 'modelCatalog', () => client.getModelCatalog()).catch(() => {});
  if (!cached.lineupProfiles) void refreshProjectCache(client, 'lineupProfiles', () => client.getLineupProfiles()).catch(() => {});
  if (!cached.pricing) void refreshProjectCache(client, 'pricing', () => client.getPricing()).catch(() => {});
  if (!cached.diagnosisConfig) {
    void refreshProjectCache(client, 'diagnosisConfig', () => client.getDiagnosisConfig()).catch(() => {});
  }
}
