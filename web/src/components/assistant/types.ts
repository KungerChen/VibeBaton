import type { WorkspaceInfo } from '../../api/client';
import type { Locale } from '../../i18n/messages';
import type { Route } from '../../lib/hashRoute';
import type { WorkspaceIdentity as Identity } from '../../lib/workspaceEvents';

export type WorkspaceIdentity = Identity & Pick<WorkspaceInfo, 'workspace_key'>;

export function workspaceName(path: string): string {
  return path.split(/[/\\]/).filter(Boolean).at(-1) ?? path;
}

export interface ProbeResult {
  plain: boolean;
  sse_text: boolean;
  tools: boolean;
  stream_tools: boolean;
  timestamp: string;
  reason: string;
}

export const DEFAULT_MEMORY_INJECT_CHARS = 3000;

export interface AdvancedConfig {
  context_window_tokens: number;
  compact_ratio: number;
  tool_call_cap: number;
  max_message_chars: number;
  session_idle_hours: number;
  /** The default for older settings is DEFAULT_MEMORY_INJECT_CHARS. Zero disables injection. */
  memoryInjectChars?: number;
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
  /** The provider the user added; absent until it has an address. */
  custom?: { base_url: string; headers: Record<string, string>; models: string[] };
  // The backend groups probe records by base URL, then by model ID.
  probes: Record<string, Record<string, ProbeResult>>;
  advanced: AdvancedConfig;
  show_thinking?: boolean;
  api_key_masked: string;
}

export interface AssistantConfigUpdate {
  mode?: AssistantConfig['mode'];
  cli?: Partial<AssistantConfig['cli']>;
  api?: Partial<AssistantConfig['api']>;
  custom?: Partial<NonNullable<AssistantConfig['custom']>>;
  advanced?: Partial<AssistantConfig['advanced']>;
  show_thinking?: boolean;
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
  context_window?: number;
}

export interface AssistantProviderOption {
  name: string;
  /** Present for a baton.toml HTTP provider, so settings can name the data destination. */
  base_url?: string;
  models: AssistantModelOption[];
  /** True when the provider's API key is already configured via credentials or env. */
  configured?: boolean;
  /** Why the models of the custom provider could not be listed. */
  error?: string;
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
  /** Workspace whose providers and readiness were captured by model discovery. */
  workspace?: WorkspaceIdentity;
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
  /** The same totals per model, most tokens first. */
  models?: { provider: string; model: string; calls: number; input_tokens: number; output_tokens: number; reported_cost_usd: number; unreported_calls: number }[];
}

export interface ViewContext {
  route?: string | null;
  run_id?: string | null;
  task_id?: string | null;
  locale?: Locale | null;
}

export type ConversationMode = 'project' | 'temporary';

export interface ChatRequest {
  message: string;
  session_id?: string | null;
  mode?: ConversationMode;
  view?: ViewContext;
  expected_workspace?: WorkspaceIdentity;
}

export interface ChatStopResponse {
  session_id: string;
  stopped: boolean;
}

export interface AssistantContextParts {
  messages: number | null;
  tools: number | null;
  system: number | null;
  memory: number | null;
}

export interface AssistantTelemetry {
  context_prompt_tokens?: number | null;
  total_input_tokens?: number | null;
  cached_tokens?: number | null;
  cache_creation_tokens?: number | null;
  output_tokens?: number | null;
  window_tokens?: number | null;
  compact_ratio?: number | null;
  context_parts?: AssistantContextParts | null;
  turn_cost_usd?: number | null;
  session_cost_usd?: number | null;
  total_cost_usd?: number | null;
  cost_source?: 'billed' | 'api_estimate' | null;
  session_cost_source?: 'billed' | 'api_estimate' | null;
  total_cost_source?: 'billed' | 'api_estimate' | null;
  cache_savings_usd?: number | null;
  steps?: number | null;
  model_ms?: number | null;
  tool_ms?: number | null;
  ttft_ms?: number | null;
  tps?: number | null;
}

export interface AssistantCompaction {
  released_tokens?: number | null;
  before_tokens?: number | null;
  after_tokens?: number | null;
  retained_turns?: number | null;
}

export interface AssistantCompactResult extends AssistantCompaction {
  divider?: ContextDivider | null;
  telemetry?: AssistantTelemetry | null;
}

export interface AssistantSessionTelemetry {
  telemetry?: AssistantTelemetry | null;
  suggestions?: readonly string[];
  turns?: readonly AssistantTelemetry[];
  compaction?: AssistantCompaction | null;
}

export type QuotaSource = 'official_cli' | 'official_api' | 'stream_event' | 'pty_probe' | 'local_ledger' | 'none';
export type QuotaWindowName = '5h' | 'weekly';

export interface QuotaWindow {
  window: QuotaWindowName;
  remaining_percent: number;
  /** Epoch seconds; null when a full window reports no reset time. */
  reset_at: number | null;
}

export interface QuotaGroup {
  id: string;
  windows: QuotaWindow[];
}

/** Provider usage summed from the local UsageLedger when no quota window is known. */
export interface QuotaLocalLedger {
  calls: number;
  tokens: number;
  estimated_cost_usd: number;
  period: string;
}

export interface AssistantQuota {
  provider: string;
  provider_label?: string;
  source?: QuotaSource;
  remaining_percent: number | null;
  reset_at: number | null;
  cooldown_until: number | null;
  requests: number | null;
  monthly_cost_usd: number | null;
  unlimited: boolean;
  /** Server epoch seconds of the snapshot; null when nothing was captured. */
  fetched_at?: number | null;
  sync_failed?: boolean;
  groups?: QuotaGroup[];
  local_ledger?: QuotaLocalLedger | null;
  /** True when the latest PTY quota probe hit its time limit. */
  probe_timeout?: boolean;
}

export interface ContextDivider extends AssistantCompaction {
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

export type CardAction =
  | 'set_budget_profile'
  | 'set_project_approval_policy'
  | 'set_run_approval_policy'
  | 'set_project_limits'
  | 'set_role_model'
  | 'pause_run'
  | 'resume_run'
  | 'run_role_doctor'
  | 'scan_cli_registry'
  | 'init_git'
  | 'switch_workspace'
  | 'save_memory'
  | 'suggest_signoff_annotation';

export type CardScope = 'project' | 'run' | 'device';
export type CardStatus = 'pending' | 'executing' | 'executed' | 'failed' | 'dismissed' | 'stale';
export type CardStaleReason = 'workspace_changed' | 'state_changed';
export type CardReceipt = Readonly<Record<string, unknown>>;

export interface CardView {
  readonly cardId: string;
  readonly action: CardAction;
  readonly scope: CardScope;
  readonly rows: readonly Readonly<{ label: string; before: unknown; after: unknown }>[];
  readonly notes: readonly string[];
  readonly workspacePath: string;
  readonly workspaceGeneration: number;
  readonly afterRepoRead: boolean;
  readonly relaxing: boolean;
  readonly status: CardStatus;
  readonly createdAt?: number;
  readonly receipt?: CardReceipt;
  readonly reason?: string;
  readonly replayed?: boolean;
}

export interface QuestionOption {
  readonly id: string;
  readonly label: string;
  readonly description?: string;
  readonly recommended?: boolean;
}

export interface QuestionItem {
  readonly id: string;
  readonly prompt: string;
  readonly options: readonly QuestionOption[];
  readonly allowCustom: boolean;
}

/** One answer per question: a listed option or, when the question allows it, custom text. */
export type QuestionAnswer = Readonly<{ questionId: string } & (
  | { optionId: string; custom?: never }
  | { custom: string; optionId?: never }
)>;

export type QuestionStatus = 'pending' | 'submitting' | 'answered';

export interface QuestionView {
  readonly groupId: string;
  readonly questions: readonly QuestionItem[];
  readonly workspacePath: string;
  readonly workspaceGeneration: number;
  readonly status: QuestionStatus;
  /** The last submitted answers. A failed send returns to pending and keeps them, including custom text. */
  readonly answers?: readonly QuestionAnswer[];
}

export interface MemoryItem {
  id: string;
  created_at: string;
  updated_at: string;
  content: string;
  tags: string[];
  source_session_id: string | null;
}

export interface MemoryOverview {
  items: MemoryItem[];
  used_chars: number;
  limit_chars: number;
  skipped_count: number;
  workspace: WorkspaceIdentity;
}

export interface AddMemoryRequest {
  content: string;
  tags?: readonly string[];
  source_session_id?: string | null;
}

export interface PatchMemoryRequest {
  /** The exact updated_at from the item the user edited. */
  expected_updated_at: string;
  content?: string;
  tags?: readonly string[];
}

export interface LogSession {
  session_id: string;
  started_at: string;
  updated_at: string;
  message_count: number;
  preview: string;
}

export interface LogRecord {
  id: string;
  at: string;
  role: 'user' | 'assistant' | 'card' | 'boundary' | 'navigate';
  text?: string;
  card?: Pick<CardView, 'action' | 'scope' | 'rows' | 'status' | 'reason'> & { card_id: string };
  code?: string;
  route?: string;
}

export interface AssistantExportRequest {
  scope: 'all' | 'selected';
  memory_ids?: readonly string[];
  session_ids?: readonly string[];
  format: 'markdown' | 'json';
  redacted: boolean;
}

export interface AssistantExportResponse {
  filename: string;
  content: string;
}

export const BUILTIN_AVATARS = ['default', 'robot', 'spark', 'compass', 'book', 'baton', 'vivi'] as const;
export type BuiltinAvatarId = typeof BUILTIN_AVATARS[number];

export type AssistantAvatar = BuiltinAvatarId
  | { kind: 'emoji'; value: string }
  | { kind: 'initials'; value: string };

export const PERSONALITY_PRESETS = [
  'concise_engineer', 'rigorous_architect', 'warm_companion', 'candid_partner', 'terse_operator', 'patient_mentor',
] as const;
export type PersonalityPresetId = typeof PERSONALITY_PRESETS[number];

// The API uses strings for both variants. Keep completions for the preset IDs.
export type AssistantPersonality = PersonalityPresetId | (string & Record<never, never>);

export type PersonaTrait = 'warmth' | 'detail' | 'lists' | 'emoji';
export type TraitLevel = 'less' | 'default' | 'more';

/** Optional fields are absent while unset; a save that leaves them out keeps the stored ones. */
export interface AssistantProfile {
  name: string;
  avatar: AssistantAvatar;
  personality: AssistantPersonality;
  traits?: Partial<Record<PersonaTrait, TraitLevel>>;
  call_me?: string;
  about_me?: string;
  instructions?: string;
}

export interface AssistantProfileResponse {
  profile: AssistantProfile;
  path_available: boolean;
  scope: 'local';
}

export type AssistantDataErrorCode =
  | 'MEMORY_CHANGED'
  | 'WORKSPACE_CHANGED'
  | 'PROFILE_PATH_UNAVAILABLE'
  | 'SECRET_DETECTED'
  | 'MEMORY_FULL'
  | 'EMPTY_SELECTION'
  | 'EXPORT_TOO_LARGE'
  | 'MODE_MISMATCH';

export type CardError = Readonly<{ ok: false; message?: string } & (
  | { status: 409; code: 'CARD_STALE'; reason: CardStaleReason }
  | { status: 409; code: 'CARD_FAILED'; reason: string }
  | { status: 409; code: 'CARD_DISMISSED' | 'SESSION_BUSY' }
  | { status: 404; code: 'CARD_NOT_FOUND' }
  /** The action is limited to the computer that runs Studio and this session reached it remotely. */
  | { status: 403; code: 'LOCAL_DESKTOP_ONLY' }
)>;

export type CardResult<T> = Readonly<{ ok: true; data: T }> | CardError;

export type ConfirmCardResult = CardResult<(
  | { status: 'executed'; receipt: CardReceipt; replayed?: boolean }
  | { status: 'failed'; reason: string; replayed: true }
) & {
  /** Current selection on a switch replay. The receipt still describes the original execution. */
  workspace?: WorkspaceIdentity;
}>;
export type RefreshCardResult = CardResult<CardView>;
export type DismissCardResult = CardResult<{ status: CardStatus }>;

export type WorkspaceDetails = WorkspaceInfo & WorkspaceIdentity;
export type StudioDestination = Exclude<Route, { view: 'none' }>;

export interface BoundaryView {
  readonly code: string;
  readonly title: string;
  readonly reason: string;
  readonly alternative: string;
  readonly entryRoute: StudioDestination;
}

export interface NavigateView {
  readonly route: StudioDestination & {
    /** Auto-open this live link once. This flag travels with the route through the panel. */
    readonly navigateNow?: true;
  };
  readonly label: string;
}

export type ChatChannel = 'api' | 'cli';
export type ChatErrorCode = 'OFFLINE' | 'MODEL_ERROR' | 'ASSISTANT_ERROR';

type ChatStatus =
  | { phase: 'starting'; workspace?: WorkspaceIdentity }
  | { phase: 'answering'; tier: Exclude<TierDecision, 'offline'>; channel: ChatChannel; provider: string; model: string;
    window_tokens?: number; compact_ratio?: number }
  | { phase: 'compacting' }
  | ({ phase: 'context' } & AssistantCompactResult)
  | { phase: 'tool'; name: string };

/** `type` is the SSE event name. Attachments carry normalized view data. */
export type ChatEvent = { session_id: string } & (
  | ({ type: 'status' } & ChatStatus)
  | { type: 'delta'; text: string }
  | { type: 'thinking_delta'; text: string }
  | { type: 'tool'; name: string; ok: boolean }
  | { type: 'card'; card: CardView }
  | { type: 'boundary'; boundary: BoundaryView }
  | { type: 'navigate'; navigate: NavigateView }
  | { type: 'question'; question: QuestionView }
  | {
    type: 'done';
    text: string;
    thinking?: string;
    stopped: boolean;
    tier: TierDecision;
    references: ChatReference[];
    usage: { prompt_tokens: number; completion_tokens: number } | null;
    reported_cost_usd: number | null;
    telemetry?: AssistantTelemetry | null;
    suggestions?: readonly string[];
    /** The origin of this turn. Phase 13 streams may omit it. */
    workspace?: WorkspaceIdentity;
    log_error?: string;
  }
  | { type: 'error'; code: ChatErrorCode; error: string; log_error?: string; provider?: string; retry_after_sec?: number }
);
