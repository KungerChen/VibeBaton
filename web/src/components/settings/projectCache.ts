import type { BatonApiClient, LineupProfilesResponse, ModelCatalogResponse, RolesConfigResponse, WorktreePresetsResponse } from '../../api/client';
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
  pending: Partial<Record<keyof ProjectSettingsData, Promise<void>>>;
}

const projectCaches = new WeakMap<object, ProjectSettingsCache>();

function cacheFor(client: object): ProjectSettingsCache {
  let cache = projectCaches.get(client);
  if (!cache) {
    cache = { data: {}, pending: {} };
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
    if (pending[key] === request) data[key] = value;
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
  return true;
}

export function clearProjectCache(client: object) {
  projectCaches.delete(client);
}

export function invalidateProjectRoles(client: object): void {
  const { data, pending } = cacheFor(client);
  delete data.rolesConfig;
  delete pending.rolesConfig;
}

export function invalidateProjectModelCatalog(client: object): void {
  const { data, pending } = cacheFor(client);
  delete data.modelCatalog;
  delete pending.modelCatalog;
}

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
