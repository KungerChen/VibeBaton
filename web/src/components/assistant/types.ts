import type { Locale } from '../../i18n/messages';

export interface ProbeResult {
  plain: boolean;
  sse_text: boolean;
  tools: boolean;
  stream_tools: boolean;
  timestamp: string;
  reason: string;
}

export interface AssistantConfig {
  mode: 'default' | 'cli' | 'api';
  cli: { provider: string; model: string; effort: string | null };
  api: {
    source: string;
    base_url: string;
    model: string;
    effort: string | null;
    headers: Record<string, string>;
  };
  // The backend groups probe records by base URL, then by model ID.
  probes: Record<string, Record<string, ProbeResult>>;
  advanced: {
    context_window_tokens: number;
    compact_ratio: number;
    tool_call_cap: number;
    max_message_chars: number;
    session_idle_hours: number;
  };
  api_key_masked: string;
}

export interface AssistantConfigUpdate {
  mode?: AssistantConfig['mode'];
  cli?: Partial<AssistantConfig['cli']>;
  api?: Partial<AssistantConfig['api']>;
  advanced?: Partial<AssistantConfig['advanced']>;
  /** An omitted key keeps the saved credential. An empty string clears it. */
  api_key?: string;
}

export type Tier = 'query_on_demand' | 'page_only' | 'offline';

/** The backend decision also describes how the answer is delivered. */
export type TierDecision =
  | 'query_on_demand_stream'
  | 'query_on_demand_typewriter'
  | 'page_only_stream'
  | 'page_only'
  | 'cli_page_only'
  | 'offline';

const DISPLAY_TIERS: Record<TierDecision, Tier> = {
  query_on_demand_stream: 'query_on_demand',
  query_on_demand_typewriter: 'query_on_demand',
  page_only_stream: 'page_only',
  page_only: 'page_only',
  cli_page_only: 'page_only',
  offline: 'offline',
};

export function tierFromDecision(decision: TierDecision): Tier {
  return DISPLAY_TIERS[decision];
}

export function isStreamingTier(decision: TierDecision): boolean {
  return decision === 'query_on_demand_stream' || decision === 'page_only_stream';
}

export interface ProbeResponse {
  base_url: string;
  model: string;
  probe: ProbeResult;
  tier: TierDecision;
  effort_fallback: boolean;
}

export interface AssistantModelOption {
  id: string;
  label: string;
  efforts: string[];
}

export interface AssistantProviderOption {
  name: string;
  /** Present for a baton.toml HTTP provider, so settings can name the data destination. */
  base_url?: string;
  models: AssistantModelOption[];
}

export interface AssistantCliOption {
  name: string;
  /** The tool name shown as the data destination for this CLI. */
  tool: string;
  /** The read-only launcher arguments the assistant adds to the configured command. */
  args: string[];
  models: AssistantModelOption[];
}

/** Non-secret workspace facts from one provider's readiness check. */
export interface AssistantProviderReadiness {
  provider_id: string;
  kind: 'cli' | 'http';
  provider_ready: boolean;
  credential_ready: boolean;
}

export interface AssistantModelsResponse {
  source: string;
  providers: AssistantProviderOption[];
  /** Ready CLIs whose configured command has a read-only launcher. */
  clis?: AssistantCliOption[];
  /** Readiness for all configured providers, including unavailable ones. */
  readiness: AssistantProviderReadiness[];
  models: AssistantModelOption[];
  allow_manual: boolean;
}

/** Cumulative local assistant usage. The ledger never contains message text. */
export interface AssistantUsage {
  calls: number;
  tokens: number;
  reported_cost_usd: number;
  unreported_calls: number;
}

export interface ViewContext {
  route?: string | null;
  run_id?: string | null;
  task_id?: string | null;
  locale?: Locale | null;
}

export interface ChatRequest {
  message: string;
  session_id?: string | null;
  view?: ViewContext;
}

export interface ChatStopResponse {
  session_id: string;
  stopped: boolean;
}

export interface ContextDivider {
  kind: 'cleared' | 'compacted' | 'fallback';
  archived_messages: {
    role: 'system' | 'user' | 'assistant' | 'tool';
    content: string | null;
    tool_calls: { id: string; name: string; arguments: string }[];
    tool_call_id: string | null;
  }[];
  note: string;
}

export interface ChatReference {
  run_id: string;
  task_id: string | null;
}

export type ChatChannel = 'api' | 'cli';
export type ChatErrorCode = 'OFFLINE' | 'MODEL_ERROR' | 'ASSISTANT_ERROR';

type ChatStatus =
  | { phase: 'starting' }
  | { phase: 'answering'; tier: Exclude<TierDecision, 'offline'>; channel: ChatChannel; provider: string; model: string }
  | { phase: 'context'; divider: ContextDivider }
  | { phase: 'tool'; name: string };

/** `type` is the SSE event name. The remaining fields are the backend JSON payload. */
export type ChatEvent = { session_id: string } & (
  | ({ type: 'status' } & ChatStatus)
  | { type: 'delta'; text: string }
  | { type: 'tool'; name: string; ok: boolean }
  | {
    type: 'done';
    text: string;
    stopped: boolean;
    tier: TierDecision;
    references: ChatReference[];
    usage: { prompt_tokens: number; completion_tokens: number } | null;
    reported_cost_usd: number | null;
  }
  | { type: 'error'; code: ChatErrorCode; error: string }
);
