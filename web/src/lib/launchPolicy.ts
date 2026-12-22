/** 发车费用锁：套餐 / 按量渠道判定与阵容备用摘要。名称规则与 src/vibebaton/dispatch_policy.py 一致。 */

export type BillingKind = 'subscription' | 'metered';

export const SUBSCRIPTION_PROVIDERS: ReadonlySet<string> = new Set([
  'claude_sub',
  'codex_sub',
  'agy_sub',
  'gemini_sub',
  'opencode_cli',
  'dsh_opencode',
]);

/** 另含所有 *_http 渠道。 */
export const METERED_PROVIDERS: ReadonlySet<string> = new Set(['dsh_deepseek']);

/** 显式计费类型优先；未知渠道默认按量处理。 */
export function isConfirmedSubscriptionProvider(
  provider: string,
  billingKind?: BillingKind | null,
): boolean {
  if (billingKind === 'subscription' || billingKind === 'metered') {
    return billingKind === 'subscription';
  }
  if (provider.endsWith('_http') || METERED_PROVIDERS.has(provider)) return false;
  return SUBSCRIPTION_PROVIDERS.has(provider);
}

export type LaunchLineupTarget = string | {
  readonly provider: string;
  readonly model?: string;
};

export interface LaunchLineupRoleLike {
  readonly provider: string;
  readonly model?: string;
  readonly fallback?: readonly LaunchLineupTarget[];
}

/**
 * Minimal lineup shape accepted by summarizeLaunchPolicy. Covers Guided lineups
 * (`roles` provider map plus `model_overrides`) and role-config layouts that
 * carry an ordered fallback list per role.
 */
export interface LaunchLineupLike {
  readonly roles: Readonly<Record<string, string | LaunchLineupRoleLike>>;
  readonly model_overrides?: Readonly<Record<string, string>>;
  readonly fallbacks?: Readonly<Record<string, readonly LaunchLineupTarget[]>>;
  readonly billingKinds?: Readonly<Record<string, BillingKind>>;
}

export interface LaunchPolicyRoleSummary {
  role: string;
  /** Primary target as `provider:model`, or `provider` when no model is set. */
  primary: string;
  /** Fallback targets in try order, each `provider:model` (or `provider`). */
  fallback: string[];
}

export interface LaunchPolicySummary {
  roles: LaunchPolicyRoleSummary[];
  /** Pay-as-you-go providers in the lineup (primary and fallback), unique in first-seen order. */
  meteredProviders: string[];
  /** True when the subscription lock is on and the lineup contains a metered provider. */
  blocked: boolean;
}

interface ParsedTarget {
  provider: string;
  model: string;
}

function parseTextTarget(spec: string, fallbackProvider = ''): ParsedTarget | null {
  const trimmed = spec.trim();
  if (!trimmed) return null;
  const colon = trimmed.indexOf(':');
  if (colon > 0) {
    const provider = trimmed.slice(0, colon).trim();
    const model = trimmed.slice(colon + 1).trim();
    return provider ? { provider, model } : null;
  }
  return fallbackProvider
    ? { provider: fallbackProvider, model: trimmed }
    : { provider: trimmed, model: '' };
}

function parseTarget(target: LaunchLineupTarget, fallbackProvider = ''): ParsedTarget | null {
  if (typeof target === 'string') return parseTextTarget(target, fallbackProvider);
  const provider = typeof target.provider === 'string' ? target.provider.trim() : '';
  if (!provider) return null;
  const rawModel = typeof target.model === 'string' ? target.model.trim() : '';
  const prefix = `${provider}:`;
  const model = rawModel.startsWith(prefix) ? rawModel.slice(prefix.length).trim() : rawModel;
  return { provider, model };
}

function formatTarget({ provider, model }: ParsedTarget): string {
  return model ? `${provider}:${model}` : provider;
}

function primaryTarget(
  role: string,
  value: string | LaunchLineupRoleLike,
  overrides?: Readonly<Record<string, string>>,
): ParsedTarget | null {
  const roleProvider = typeof value === 'string' ? value.trim() : value.provider.trim();
  if (!roleProvider) return null;
  const override = overrides?.[role];
  if (typeof override === 'string' && override.trim()) {
    const parsed = parseTextTarget(override, roleProvider);
    if (parsed) return parsed;
  }
  if (typeof value !== 'string') return parseTarget({ provider: roleProvider, model: value.model });
  return { provider: roleProvider, model: '' };
}

function fallbackTargets(
  role: string,
  value: string | LaunchLineupRoleLike,
  fallbacks?: Readonly<Record<string, readonly LaunchLineupTarget[]>>,
): readonly LaunchLineupTarget[] {
  const explicit = fallbacks?.[role];
  if (explicit !== undefined) return explicit;
  return typeof value === 'string' ? [] : value.fallback ?? [];
}

export function summarizeLaunchPolicy(
  lineup: LaunchLineupLike,
  subscriptionOnly: boolean,
): LaunchPolicySummary {
  const roles: LaunchPolicyRoleSummary[] = [];
  const meteredProviders: string[] = [];
  const seenMetered = new Set<string>();

  const recordMetered = (target: ParsedTarget): ParsedTarget => {
    if (!isConfirmedSubscriptionProvider(target.provider, lineup.billingKinds?.[target.provider])
        && !seenMetered.has(target.provider)) {
      seenMetered.add(target.provider);
      meteredProviders.push(target.provider);
    }
    return target;
  };

  for (const [role, value] of Object.entries(lineup.roles)) {
    const primary = primaryTarget(role, value, lineup.model_overrides);
    if (!primary) continue;
    recordMetered(primary);
    const fallback: string[] = [];
    for (const target of fallbackTargets(role, value, lineup.fallbacks)) {
      const parsed = parseTarget(target);
      if (!parsed) continue;
      recordMetered(parsed);
      fallback.push(formatTarget(parsed));
    }
    roles.push({ role, primary: formatTarget(primary), fallback });
  }

  return {
    roles,
    meteredProviders,
    blocked: subscriptionOnly && meteredProviders.length > 0,
  };
}
