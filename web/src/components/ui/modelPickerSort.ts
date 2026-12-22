import { isConfirmedSubscriptionProvider, type BillingKind } from '../../lib/launchPolicy';

export interface ModelPickerSortContext {
  readyProviders?: ReadonlySet<string> | string[];
  cooldownProviders?: ReadonlySet<string> | string[];
  subscriptionOnly?: boolean;
  billingKinds?: Readonly<Record<string, BillingKind>>;
  /** 渠道集合对应的快照时间。冷却是否到期由调用方判断。 */
  nowSec?: number;
}

type Classification =
  | { rank: 0; hint: null }
  | { rank: 1; hint: 'not_ready' }
  | { rank: 2; hint: 'cooldown' }
  | { rank: 3; hint: 'metered_locked' };

function contains(providers: ReadonlySet<string> | string[] | undefined, provider: string) {
  return Array.isArray(providers) ? providers.includes(provider) : providers?.has(provider);
}

export function classifyOption({ provider }: { provider: string }, ctx: ModelPickerSortContext): Classification {
  if (ctx.subscriptionOnly && !isConfirmedSubscriptionProvider(provider, ctx.billingKinds?.[provider])) return { rank: 3, hint: 'metered_locked' };
  if (contains(ctx.cooldownProviders, provider)) return { rank: 2, hint: 'cooldown' };
  if (ctx.readyProviders === undefined || contains(ctx.readyProviders, provider)) return { rank: 0, hint: null };
  return { rank: 1, hint: 'not_ready' };
}

/** 同级按输入顺序入桶，保留选项引用和渠道各自的窗口信息。 */
export function sortModelPickerOptions<T extends { provider: string }>(
  options: readonly T[], ctx?: ModelPickerSortContext,
): readonly T[] {
  if (!ctx) return options;
  const buckets: T[][] = [[], [], [], []];
  for (const option of options) buckets[classifyOption(option, ctx).rank].push(option);
  return buckets.flat();
}
