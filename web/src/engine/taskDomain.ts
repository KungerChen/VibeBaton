import type { SceneDomain } from '../api/client';

const VALID_DOMAINS = new Set<SceneDomain>(['backend', 'frontend', 'copy']);

function asDomain(value: unknown): SceneDomain | null {
  if (typeof value !== 'string') return null;
  const normalized = value.trim().toLowerCase() as SceneDomain;
  return VALID_DOMAINS.has(normalized) ? normalized : null;
}

export function taskDomain(task: Record<string, unknown>): SceneDomain | null {
  const direct = asDomain(task.domain);
  if (direct) return direct;
  if (typeof task.spec_json === 'string' && task.spec_json.trim()) {
    try {
      const parsed = JSON.parse(task.spec_json) as unknown;
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        return asDomain((parsed as Record<string, unknown>).domain);
      }
    } catch {
      return null;
    }
  }
  return null;
}
