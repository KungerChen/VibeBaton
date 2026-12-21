import type { ReadinessReason, WorkspaceReadiness } from './GuidedSetupStep';
import { activeProviderQuotas, type NormalizedProviderQuota, type QuotaRowInput } from './QuotaStatus';

export type LaunchReadinessState = WorkspaceReadiness['state'] | 'checking' | 'cooldown';

export interface LaunchReadinessInput {
  readiness: WorkspaceReadiness | null;
  failed: boolean;
  checking: boolean;
  nowSec: number;
  quotas?: readonly QuotaRowInput[] | null;
  /** 仅列出本次发车必须使用的渠道，空阵容不因全局配额而阻塞。 */
  requiredProviders: readonly string[];
  blockingReasons?: readonly string[];
}

export type LaunchReadinessItem =
  | { code: 'check_failed' }
  | { code: 'launch_blocked'; message: string }
  | ReadinessReason
  | { code: 'cooldown'; quota: NormalizedProviderQuota };

export interface LaunchReadinessResult {
  state: LaunchReadinessState;
  pendingCount: number;
  items: readonly LaunchReadinessItem[];
}

/** 硬阻塞 > 检查中 > 当前阵容冷却 > 部分就绪 > 就绪。检查进度本身不计为待处理项。 */
export function launchReadiness(input: LaunchReadinessInput): LaunchReadinessResult {
  const { failed, checking, quotas, nowSec, requiredProviders, blockingReasons = [] } = input;
  // 检查失败时旧工作区结论已失效，独立的发车限制仍然有效。
  const workspace = failed ? null : input.readiness;
  const items: LaunchReadinessItem[] = [];
  if (failed) items.push({ code: 'check_failed' });
  for (const message of new Set(blockingReasons.map(reason => reason.trim()).filter(Boolean))) {
    items.push({ code: 'launch_blocked', message });
  }
  const missing = new Set<string>();
  for (const reason of workspace?.reasons ?? []) {
    if (reason.code === 'tools_unavailable') {
      for (const provider of reason.providers) missing.add(provider);
    } else if (!items.some(item => item.code === reason.code)) {
      items.push({ code: reason.code });
    }
  }
  const blocked = items.length > 0 || workspace?.state === 'blocked';
  const remaining = new Set(requiredProviders);
  let cooling = false;
  for (const quota of activeProviderQuotas(quotas, nowSec)) {
    if (!remaining.delete(quota.provider)) continue;
    items.push({ code: 'cooldown', quota });
    cooling = true;
  }
  if (missing.size) items.push({ code: 'tools_unavailable', providers: [...missing] });

  const state = blocked ? 'blocked'
    : checking || !workspace ? 'checking'
    : cooling ? 'cooldown'
    : missing.size || workspace.state === 'partial' ? 'partial'
    : 'ready';
  return { state, pendingCount: items.length, items };
}
