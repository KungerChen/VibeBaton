import { DEMO_ROLES_CONFIG, demoProviderHealth } from '../data/demoConfig';
import { PRESET_REGISTRY, findPreset, presetToItem } from '../data/presets';
import { simulateGraph, validateGraph } from '../engine/localSimulator';
import type { Locale } from '../i18n/messages';
import { beginProviderNames, registerProviderDisplayNames } from '../i18n/presets';
import { isWorkspaceIdentity, type WorkspaceIdentity } from '../lib/workspaceEvents';
import type { RecoveryPlan } from './recovery';
import {
  derivePreset, gatesForPreset, normalizeGates,
  type APPROVAL_PRESETS, type ApprovalGate, type ApprovalPreset,
} from '../policy/approvalPolicy';
import type {
  AttentionCategory,
  AttentionSeverity,
  BatonCaseBundle,
  BudgetConfigResponse,
  BudgetProfile,
  CredentialStatus,
  CredentialVerifyResult,
  CustomPricingUpdate,
  DoctorRoleRequest,
  DoctorRoleResult,
  GraphValidationResult,
  LaunchRunRequest,
  LimitsConfigResponse,
  LiveRunSnapshot,
  PresetItem,
  PricingCacheStatus,
  PricingModelEntry,
  PricingStatusResponse,
  PricingSyncResponse,
  ProviderQuotaEntry,
  RemoteAccessConfigResponse as BaseRemoteAccessConfigResponse,
  RemoteAuthHealthInfo,
  RemoteAuthSessionStatus as BaseRemoteAuthSessionStatus,
  RemotePairingResult,
  RemoteSessionEntry,
  RfcReadinessResult,
  RoleConfig,
  RolesConfigResponse as BaseRolesConfigResponse,
  RunLimitAttention,
  RunLimitReached,
  RunLimits,
  RunListItem,
  Scenario,
  SimulationResult,
  WorkflowGraph,
} from '../types/graph';
import type {
  DiagnosisChatRequest,
  DiagnosisChatResult,
  DiagnosisConfigResponse,
  DiagnosisSettings,
  PostRunHandoffRequest,
  PostRunHandoffResult,
  RetryRunRequest,
  RetryRunResult,
  RunDiagnosisResponse,
  RunHandoffResponse,
  StartRunDiagnosisRequest,
  StartRunDiagnosisResult,
} from './diagnosis';
import { checkRfcReadiness } from './offlineRfc';

export type ApiMode = 'local' | 'demo';
export type {
  ProviderQuotaEntry,
  RemoteAuthHealthInfo,
  RemotePairingResult,
};

export interface RemoteAuthSessionInfo extends RemoteSessionEntry {
  kind?: 'desktop' | 'remote';
}

export interface RemoteAuthSessionStatus extends BaseRemoteAuthSessionStatus {
  session?: RemoteAuthSessionInfo | null;
}

export interface RemoteAccessConfigResponse extends BaseRemoteAccessConfigResponse {
  sessions: Array<RemoteAuthSessionInfo & { current?: boolean }>;
}

/** Known error details are retained alongside any future server fields. */
export interface ApiErrorDetails extends RunApprovalState {
  blocked_providers?: string[];
  error?: string;
  code?: string;
  codes?: string[];
  conflicts?: string[];
  base_head?: string;
  gates?: GateCommandResult[];
  fallback?: WorkflowRecommendation;
  merged_commit?: string;
  guidance?: string;
  run_id?: string;
  run_status?: RunStatus;
  policy_version?: number;
  /** Present on a LAUNCH_PREFLIGHT refusal when a role's primary provider is not ready. */
  not_ready?: LaunchNotReadyEntry[];
  [key: string]: unknown;
}

export class ApiError extends Error {
  constructor(public readonly status: number, message: string, public readonly data?: ApiErrorDetails) {
    super(message);
    this.name = 'ApiError';
  }

  get code(): string | undefined {
    return typeof this.data?.code === 'string' ? this.data.code : undefined;
  }

  get unattendedChange() {
    if (this.status !== 409) return;
    const code = this.code;
    if (code === 'UNATTENDED_PREVIEW_CHANGED' || code === 'UNATTENDED_CHECKLIST_CHANGED') return code;
  }
}

type WireRoleConfig = Omit<RoleConfig, 'fallback'> & {
  fallback: (string | { provider: string; model: string })[];
};

/** The configured providers, ready or not; older servers answer with the full roles config instead. */
export type ConfiguredProvidersResponse = Pick<RolesConfigResponse, 'workspace' | 'provider_display_names'>
  & { providers: Record<string, { display_name?: string }> };

type WireRolesConfigResponse = Omit<RolesConfigResponse, 'roles'> & {
  roles: Record<string, WireRoleConfig>;
};

type WirePricingStatusResponse = Omit<PricingStatusResponse, 'cache'> & {
  cache: PricingCacheStatus | (Omit<PricingCacheStatus, 'fetched_at'> & { fetched_at: number });
};

type WirePricingSyncResponse = Omit<PricingSyncResponse, 'catalog'> & {
  catalog: WirePricingStatusResponse;
};

export type RunDecision = 'approve' | 'reject' | 'reassign_reviewer' | 'waive_once' | 'redo' | 'abort';

/** `plan_signoff` comes from the launch option to pause after planning; it is not an approval gate. */
export type DecisionKind = Exclude<ApprovalGate, 'final_merge'> | 'merge_conflict' | 'general' | 'plan_signoff';

/** Why an open decision exists and how a person can clear it; absent on ordinary decisions. */
export interface OpenDecisionDetail {
  reason?: string;
  provider?: string;
  login_cmd?: string | null;
  api_key_env?: string | null;
  /** The gate command that could not start, when the reason is `gate_environment_error`. */
  command?: string;
  /** Why that command could not start, when the reason is `gate_environment_error`. */
  environment_error?: string;
}

/** A resolve refusal because the provider's sign-in is still expired; the decision stays open. */
export interface ProviderStillNotReadyDetail {
  code: 'PROVIDER_STILL_NOT_READY';
  provider: string;
  reason: string;
  login_cmd: string | null;
  api_key_env: string | null;
}

/** True for the 409 refusal that leaves an auth-expired decision unanswered. */
export function isProviderStillNotReadyError(failure: unknown): boolean {
  if (typeof failure !== 'object' || failure === null) return false;
  const error = failure as { code?: unknown; data?: { code?: unknown } };
  return (error.code ?? error.data?.code) === 'PROVIDER_STILL_NOT_READY';
}

export interface ApprovalPolicySummary {
  gates: ApprovalGate[];
  preset: ApprovalPreset;
}

export interface ApprovalPolicySnapshot extends ApprovalPolicySummary {
  version: number;
}

/** The server derives the preset name when given an explicit gate list. */
export type ApprovalPolicyInput = keyof typeof APPROVAL_PRESETS | readonly ApprovalGate[];

export interface OpenDecision extends OpenDecisionDetail, RepairDecisionBinding {
  decision_id: string;
  decision_kind: DecisionKind;
  milestone_id: string | null;
  task_id: string | null;
  candidate_sha: string | null;
  /** Its own question, from the event that opened it; that event may no longer be in the snapshot. */
  prompt?: string;
  /** The answers the server takes when no model is eligible; absent when it takes approve and reject. */
  options?: RunDecision[];
  /** Models that may not review the node this decision is about. */
  blocked_reviewers?: string[];
}

/**
 * What one approval may continue. `review_retry` and `review_auth` only re-review the same candidate; only
 * `repair_paths` grants new files, and only those listed in its request.
 */
export type ApprovalPurpose =
  | 'review_retry' | 'review_auth' | 'scope_amendment' | 'repair_paths'
  | 'merge_conflict' | 'plan_signoff' | 'milestone_signoff' | 'final_merge';

export type RepairPathOperation = 'create' | 'modify' | 'delete' | 'rename';

export interface RepairNodeKey {
  run_id: string;
  node_kind: 'task' | 'milestone';
  target_id: string;
}

export interface RepairCandidate {
  node: RepairNodeKey;
  cycle: number;
  candidate_id: string;
  base_sha: string;
  candidate_sha: string;
  tree_sha: string;
  repair_contract: number;
}

/** The engine-generated exact path request; a rename lists each end as its own entry. */
export interface RepairPathRequest {
  baseline: { candidate: RepairCandidate; round: number };
  missing: { issue_id: string; path: string; operation: RepairPathOperation; reason: string }[];
}

/** The decision's binding on repair-contract runs; absent on older runs and ordinary decisions. */
export interface RepairDecisionBinding {
  purpose?: ApprovalPurpose;
  cycle?: number;
  candidate_id?: string;
  /** Only with `purpose: 'repair_paths'`; approving it requires echoing `repair_paths_digest`. */
  repair_paths?: RepairPathRequest;
  repair_paths_digest?: string;
}

/** Absent on pre-policy servers. A null policy means the run has no recorded snapshot. */
export interface RunApprovalState {
  approval_policy?: ApprovalPolicySnapshot | null;
  open_decisions?: OpenDecision[];
}

export interface HumanInterventions {
  total: number;
  by_category: {
    decision: number;
    failure_action: number;
    run_control: number;
    outcome: number;
    policy: number;
    scope_extension: number;
  };
  required_signoffs: number;
}

/** How much unfinished work one open decision or inbox item holds up. */
export interface BlockedScope {
  in_milestone: number;
  later_milestones: number;
  later_tasks: number;
}

export type RunSnapshot = LiveRunSnapshot & RunApprovalState & {
  unattended?: UnattendedChecklist;
  human_interventions?: HumanInterventions;
  /** By `decision_id` of each open decision; absent from older servers. */
  decision_blocking?: Record<string, BlockedScope>;
};

export interface UpdateRunApprovalPolicyRequest {
  gates: readonly ApprovalGate[];
  expected_policy_version: number;
  idempotency_key: string;
}

export interface UpdateRunApprovalPolicyResult extends ApprovalPolicySnapshot {
  open_decisions: OpenDecision[];
  newly_exempt_decision_ids: string[];
}

export interface ResolveRunRequest {
  decision: RunDecision;
  note?: string;
  decision_id?: string;
  expected_policy_version?: number;
  idempotency_key?: string;
  auto_approve_same_kind?: boolean;
  source?: 'human' | 'policy_apply';
  /** The digest of the exact path request the user reviewed; required to approve a `repair_paths` decision. */
  repair_paths_digest?: string;
  /** The model that takes over; required by `reassign_reviewer`. */
  review_model?: string;
}

export interface ResolveRunResult {
  run_id: string;
  decision: RunDecision;
  daemon_pid: number | null;
}

export interface RolesConfigUpdateRequest {
  policies: { approval_policy: ApprovalPolicyInput };
}

export interface RolesConfigUpdateResult {
  policies: { approval_policy: ApprovalPolicySummary };
}

/** Host-level Studio settings (`~/.vibebaton/studio_settings.json`). */
export interface RegressionSettings {
  platform: 'windows' | 'linux' | 'other';
  enabled: boolean;
  can_disable: boolean;
  runtime?: { revision: string; fingerprint: string; protections: string[] };
}

/** Experimental PTY quota probe preferences (`/api/studio-settings/pty-quota`, local desktop only). */
export interface PtyQuotaProbeSettings {
  enabled: boolean;
  auto_probe: boolean;
  /** Whole minutes, 1 to 1440. */
  interval_minutes: number;
}

export interface StudioSettings {
  cli_scan_cache_minutes: number;
  show_console_on_launch?: boolean;
}

/** The project Studio opens first and the folder that holds its local files (`/api/studio-settings/storage`). */
export interface StudioStorage {
  default_workspace: string | null;
  data_dir: string;
  is_default_data_dir: boolean;
  /** Set after a move: used once Studio restarts. */
  pending_data_dir: string | null;
}

export interface RestartStudioResult {
  ok: boolean;
  restarting: boolean;
  port: number;
}

export interface RolesConfigResponse extends BaseRolesConfigResponse {
  providers: Record<string, BaseRolesConfigResponse['providers'][string] & { display_name?: string }>;
  unattended?: UnattendedSettings;
  /** Absent on pre-policy servers. */
  policies?: RolesConfigUpdateResult['policies'] & { subscription_only?: boolean; review_separation?: ReviewSeparationPolicy; review_separation_defaulted?: boolean };
  /** The workspace these values were read from; form saves send it back so a switched server refuses them. */
  workspace?: WorkspaceIdentity;
  /** Server-discovered provider display names (e.g. local DSH channels). */
  provider_display_names?: Record<string, string>;
  /** Each built-in role as it is shipped, "provider:model@effort"; absent on older servers. */
  role_defaults?: Record<string, string>;
  /** The providers that can do each role's work; absent on older servers. */
  role_providers?: Record<string, string[]>;
}

// Guided Studio payloads. These mirror the M1 backend contracts in
// src/vibebaton/cli_registry.py, src/vibebaton/brainstorm.py and src/vibebaton/web_server.py.

export type CliDriverTier = 'official' | 'community';
export type CliScanStatus = 'ready' | 'installed_unauthenticated' | 'missing' | 'prereq_missing';

export interface CliDriver {
  id: string;
  name: string;
  tier: CliDriverTier;
  binary: string;
  summary_en: string;
  summary_zh: string;
  prereq: string[];
  install_cmd: string[];
  login_cmd: string[];
  official_url: string;
  command_template: string[];
  version_cmd: string[];
  provider_ids: string[];
  env_keys: string[];
  auth_check_cmd?: string[] | null;
}

export interface CliTag {
  id: string;
  label_en: string;
  label_zh: string;
  summary_en: string;
  summary_zh: string;
}

/** A runtime the drivers name in `prereq`, with its download pages and per-platform install argv. */
export interface CliPrereq {
  id: string;
  name: string;
  url_en: string;
  url_zh: string;
  install?: Record<string, string[]>;
}

export interface CliRegistry {
  schema_version: number;
  drivers: CliDriver[];
  tags: CliTag[];
  /** Absent on older servers. */
  prereqs?: CliPrereq[];
}

export interface CliScanEntry {
  id: string;
  status: CliScanStatus;
  binary_path: string | null;
  version: string | null;
  prereq_missing: string[];
  reason_en: string;
  reason_zh: string;
  /** True only when the driver's auth check passed; absent on older scans. */
  auth_verified?: boolean;
  /** Key names, any one of which would let the ready tool run; absent on older scans. */
  keys_needed?: string[];
}

/** A tool counts as ready only when its scan says so and it needs no key. */
export function cliEntryReady(entry: Pick<CliScanEntry, 'status' | 'keys_needed'> | undefined): boolean {
  return entry?.status === 'ready' && !entry.keys_needed?.length;
}

/** A registered prerequisite on the server's host; `install_cmd` is null when the platform has none. */
export interface CliPrereqStatus {
  id: string;
  present: boolean;
  install_cmd: string[] | null;
  can_install: boolean;
}

export interface CliScanResult {
  drivers: CliScanEntry[];
  http_api_keys_present: string[];
  /** Unix seconds. */
  scanned_at: number;
}

export interface RecommendedLineup {
  ready: boolean;
  /** Role name -> provider id. */
  roles: Record<string, string>;
  /** Optional role name -> "provider:model@effort" override chosen by the user. */
  model_overrides?: Record<string, string>;
  /** True when the user changed the recommended team by hand. */
  customized?: boolean;
  /** That was for an earlier run: later settings still count. False marks a team chosen on this launch page. */
  remembered?: boolean | null;
  budget?: BudgetProfile;
  source: 'cli' | 'http' | 'mixed';
  notes_en: string;
  notes_zh: string;
  /** Scan responses only: the providers a lineup may use; absent on older servers. */
  providers_ready?: string[];
}

export interface SavedLineupProfile {
  id: string;
  name: string;
  roles: Record<string, string>;
  model_overrides: Record<string, string>;
  panelists?: PanelSpecialist[];
  updated_at: number;
}

export interface LastUsedLineup {
  roles: Record<string, string>;
  model_overrides: Record<string, string>;
  profile_id: string | null;
  profile_name: string | null;
  panelists?: PanelSpecialist[];
  panel_auto_team?: boolean;
  updated_at: number;
}

export interface LineupProfilesResponse {
  profiles: SavedLineupProfile[];
  last_used: LastUsedLineup | null;
  /** Saved settings the server just corrected (shown once; the fix is already saved). */
  corrections?: EffortCorrection[];
}

export interface SaveLineupProfileResponse extends LineupProfilesResponse {
  profile: SavedLineupProfile;
}

export interface ModelCatalogEntry {
  id: string;
  label: string;
  family: string;
  providers: string[];
  /** Providers whose own lists confirm this model. Absent on older servers. */
  provider_listed?: string[];
  status: 'latest' | 'legacy' | 'synced';
  cost_tier: 'flagship' | 'standard' | 'eco';
  rank: number;
  /** Generic context window when no provider-specific entry applies. */
  context_window?: number;
  /** Per-provider context windows; each provider's own window wins over context_window. */
  provider_context_windows?: Record<string, number>;
  efforts: string[];
  default_effort: string;
  /** Allowed efforts per provider; an empty list means the tool takes no effort at all. */
  provider_efforts?: Record<string, string[]>;
  /** Where each provider's list came from: a tool's own list, a tool declaration, feed flags, or a default. */
  effort_sources?: Record<string, 'cli_models' | 'cli_declared' | 'feed' | 'default'>;
  /** Each provider's legal default effort ("" when it takes none). */
  provider_defaults?: Record<string, string>;
  /** Speed tiers a provider's tool advertises for the model (Codex: ["fast"]); absent means unknown. */
  provider_speeds?: Record<string, string[]>;
}

/** A saved setting the server changed because its tool does not offer that effort. */
export interface EffortCorrection {
  where?: string;
  role: string;
  before: string;
  after: string;
  reason: string;
}

export interface TierRecommendation {
  providers: string[];
  model: string;
  effort: string;
  /** Served by the catalog: each listed provider's legal effort in the current catalog ("" = none). */
  efforts_by_provider?: Record<string, string>;
  note_en: string;
  note_zh: string;
}

export interface ModelCatalogResponse {
  models: ModelCatalogEntry[];
  tier_recommendations: Record<string, TierRecommendation[]>;
  role_tiers: Record<string, string>;
  efforts: { id: string; label: string }[];
  cache: {
    path: string;
    fetched_at: number | null;
    local_refreshed_at?: number | null;
    refreshing?: boolean;
    age_sec: number | null;
    stale: boolean;
    /** Last background sync failure; cleared after the next successful fetch. */
    last_error?: string | null;
    refresh_interval_hours: number;
  };
  provider_display_names?: Record<string, string>;
}

export interface ModelCatalogSyncResponse {
  ok: boolean;
  fetched: boolean;
  skipped_fresh: boolean;
  added_count: number;
  error: string | null;
  catalog: ModelCatalogResponse;
  provider_display_names?: Record<string, string>;
}

export interface CliRegistryScanResponse {
  scan: CliScanResult;
  lineup: RecommendedLineup;
  /** Absent on older servers. */
  prereqs?: CliPrereqStatus[];
  provider_display_names?: Record<string, string>;
}

/** A tool (`cliId`) or a registered prerequisite (`prereq`); the server picks the command from its registry. */
export type CliInstallRequest = {
  cliId: string;
  /** Installing runs a registry recipe on the host, so callers must confirm explicitly. */
  confirmed: true;
} | {
  prereq: string;
  confirmed: true;
};

export interface CliInstallResult {
  id: string;
  ok: boolean;
  command: string[];
  returncode: number;
  output: string;
}

export interface CliLoginResult {
  id: string;
  launched: boolean;
  command: string[];
  message_en: string;
  message_zh: string;
}

export interface NotificationSettings {
  enabled: boolean;
  desktop_toast: boolean;
  terminal_bell: boolean;
  on_waiting_human: boolean;
  on_ready_for_final_gate: boolean;
  on_failed: boolean;
  on_paused: boolean;
  on_long_cooldown_sec: number;
  quiet_hours_enabled: boolean;
  quiet_hours_start: string;
  quiet_hours_end: string;
  quiet_hours_timezone: string;
}
export interface NotificationSettingsResponse extends NotificationSettings {
  readonly workspace: WorkspaceIdentity;
  readonly webhook_url_masked: string;
  readonly server_timezone: string;
}
export interface MergeTargetInfo {
  project: string;
  run_id: string;
  base_ref: string | null;
  merge_sha: string | null;
  /** The workspace this was read from; the merge has to go to the same one. */
  workspace?: WorkspaceIdentity;
}

export interface WorkspaceInfo {
  readonly workspace_key?: string;
  path: string;
  /** The local server includes the generation when reading or selecting the workspace. */
  generation?: number;
  is_git_repo: boolean;
  branch: string | null;
  has_commits: boolean;
  has_rfc: boolean;
  config_is_default?: boolean;
}

/** Where a new run would start. `sha` is null when the base branch does not exist, `uncommitted` when Git could not tell. */
export interface LaunchBase {
  branch: string;
  sha: string | null;
  current_branch: string | null;
  uncommitted: number | null;
}

export interface BrowseWorkspaceResult {
  cancelled: boolean;
  path: string | null;
  workspace: WorkspaceInfo;
}

export interface InitGitResult extends WorkspaceInfo {
  created: boolean;
}

export type UnattendedSettings = Record<'enabled' | 'confirm_node_budget' | 'use_recommended_limits', boolean>;
export type PhaseMetric = 'invocations' | 'model_minutes' | 'reported_cost_usd' | 'rework';
/** No stop and no remaining amount for a reminder-only metric. */
export type PhaseLimits = Record<PhaseMetric, { warn: number; stop: number | null }>;
export interface PhaseBudget {
  limits: PhaseLimits;
  usage: Record<PhaseMetric, number>;
  remaining: Record<PhaseMetric, number | null>;
  coverage: { reported: number; total: number };
}

export interface UnattendedOverrides extends Partial<UnattendedSettings> {
  limits?: Partial<PhaseLimits>;
}
export interface UnattendedPreviewRequest extends Pick<GuidedLaunchRunRequest, 'approval_policy' | 'pause_after_plan'> {
  expected_workspace: WorkspaceIdentity;
  size?: ProjectSize | null;
  parent_run_id?: string;
  unattended?: UnattendedOverrides;
}
export interface UnattendedPreview extends PhaseBudget {
  workspace: WorkspaceIdentity;
  settings: UnattendedSettings;
  approval_policy: ApprovalPolicySummary;
  pause_after_plan: boolean;
  history_coverage: PhaseBudget['coverage'];
  confirmation: string;
}

type UnattendedConfirmation = Pick<UnattendedPreview, 'confirmation'>;
export type OutlierResult = Record<'before' | 'after', PhaseLimits>;
export interface UnattendedChecklist extends PhaseBudget {
  merge_sha: string | null;
  outlier?: OutlierResult;
  unresolved: string[];
  actions: {
    run_id: string;
    node_id: string;
    kind: 'retry' | 'retry_with_scope' | 'retry_with_gate_timeout' | 'milestone_amendment';
    reason: string;
    model_changes: { from: string; to: string }[];
    added_paths: string[];
    cost_usd: number | null;
    flags: {
      sha: string;
      path: string;
      kind: 'test_modified' | 'test_deleted' | 'verify_cmd' | 'config' | 'out_of_scope';
      tags?: ('assertion_removed' | 'skip_added')[];
    }[];
  }[];
}

export type UnattendedClient = Pick<BatonApiClient,
  'createWorkspace' | 'setUnattendedConfig' | 'previewUnattended' | 'updatePhaseLimits' | 'markOutlier'>;

export interface BrainstormMessage {
  role: 'user' | 'assistant';
  content: string;
}

export interface BrainstormChatRequest {
  /** Full conversation so far, oldest first; must end with a user message. */
  messages: BrainstormMessage[];
  /** The workspace identity returned with the Guided session. */
  expected_workspace?: WorkspaceIdentity;
  scenario?: string | null;
  offline?: boolean;
  locale?: 'en' | 'zh';
  /** The Guided lineup's L0 choice: `{brainstorm_and_final_gate: "provider:model@effort"}`. */
  model_overrides?: Record<string, string>;
  /** The Guided lineup's L0 provider when it has no explicit model. */
  role_providers?: Record<string, string>;
  requested_l0_model?: string | null;
  latest_rfc_draft?: string;
  revision_context?: RevisionContext | null;
  /** Backwards-compatible server alias for revision_context. */
  revision?: RevisionContext | null;
  failure_context?: string;
  previous_lineup?: WorkflowLineup | null;
}

export interface RevisionContext {
  prior_rfc: string;
  requested_changes: string;
  failure_context?: string | null;
}

export interface BlueprintCard {
  title: string;
  summary: string;
  deliverables: string[];
  touched_areas: string[];
  verification_plan: string[];
  /** 0-100, equals the RFC readiness score. */
  readiness_score: number;
  ready_to_launch: boolean;
}

export interface BrainstormTurnResult {
  reply: string;
  rfc_markdown: string;
  blueprint: BlueprintCard;
  /** null when the deterministic offline composer produced the turn. */
  provider_used: string | null;
  offline: boolean;
  guide: BrainstormGuide;
  /** Sanitized reason for an offline fallback or a protected-draft retry. */
  error: string | null;
  requested_model?: string | null;
  responding_model?: string | null;
  retryable?: boolean;
  recommendation?: WorkflowRecommendation;
  session_revision?: number;
}

export type ChecklistId = 'what' | 'who' | 'scope' | 'limits' | 'done';
export type ChecklistStatus = 'clear' | 'assumed' | 'open';

export interface ChecklistItem {
  id: ChecklistId;
  status: ChecklistStatus;
  /** One plain sentence; empty while the item is open. */
  value: string;
}

export interface BrainstormGuide {
  /** The single question of this turn; empty when nothing is left to ask. */
  question: string;
  /** 0-4 clickable answers; the page adds its own "not sure" button. */
  options: string[];
  /** Always the five ids, in order: what, who, scope, limits, done. */
  checklist: ChecklistItem[];
  size?: ProjectSize | null;
}

export type ProjectSize = 'small' | 'medium' | 'large';
export type WorkflowMode = 'interactive' | 'overnight' | 'panel';
export interface WorkflowLineup {
  roles: Record<string, string>;
  model_overrides: Record<string, string>;
  size?: ProjectSize;
  /** True once the user changed this team by hand; recommendations then keep it. */
  customized?: boolean;
  remembered?: boolean | null;
  budget?: BudgetProfile;
}

export interface PanelSpecialist {
  id: string;
  perspective: string;
  provider: string;
  /** `model` or `model@effort`. */
  model: string;
}

export interface CrossReviewSeat {
  readonly id: string;
  readonly provider: string;
  readonly model: string;
  /** Empty when the specialist has no explicit effort. */
  readonly effort: string;
}

export interface CrossReviewSnapshot {
  readonly seats: readonly CrossReviewSeat[];
  readonly synthesizer: { readonly provider: string; readonly model: string };
  readonly planned_calls: number;
}

export interface CrossReviewPlanChangedResponse extends ApiErrorDetails {
  code: 'snapshot_missing' | 'ineligible' | 'plan_changed';
  snapshot: CrossReviewSnapshot | null;
}

export class CrossReviewPlanChangedError extends ApiError {
  declare readonly data: CrossReviewPlanChangedResponse;

  constructor(data: CrossReviewPlanChangedResponse, message = 'Cross-review plan needs confirmation') {
    super(409, message, data);
    this.name = 'CrossReviewPlanChangedError';
  }

  override get code(): CrossReviewPlanChangedResponse['code'] {
    return this.data.code;
  }

  get snapshot(): CrossReviewSnapshot | null {
    return this.data.snapshot;
  }
}

export type RepairEffort = '' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh' | 'max' | 'ultra';

/** One canonical execution target; `effort` and `speed` are empty when the target has none. */
export interface RepairTarget {
  role: string;
  provider: string;
  model: string;
  effort: RepairEffort;
  speed: string;
}

export interface RepairOption {
  target: RepairTarget;
  /** A different expert model took over; recorded apart from a capability step-up. */
  role_takeover: boolean;
  capability_upgrade: boolean;
  availability_fallback: boolean;
}

export type RepairSlotRestriction = '' | 'locked' | 'fixed_effort' | 'unknown_effort';

/** One execution seat: where repair starts, the approved targets in order and why it can go no further. */
export interface RepairSlot {
  start: RepairTarget;
  upgrades: RepairOption[];
  takeovers: RepairOption[];
  fallbacks: RepairTarget[];
  highest_effort: RepairEffort;
  restriction: RepairSlotRestriction;
  /** Empty when ready; otherwise a server reason such as `provider_removed` or `invalid_command`. */
  unavailable_reason: string;
  verified_capability: boolean;
}

export interface RepairSeat {
  target: RepairTarget;
  source: 'scene' | 'lineup' | 'default' | 'pinned' | 'node' | 'retry';
  purpose: 'execute' | 'core' | 'expert' | 'review';
  fallback: boolean;
  allocated: boolean;
  allocation_source: 'primary' | 'fallback' | 'plan';
  shadowed_pin: boolean;
}

export interface RepairAuthorization {
  workspace: string;
  seats: RepairSeat[];
  allow_repair_effort_step_up: boolean;
  escalate_role: string;
  lineup_digest: string;
  scenes_digest: string;
  exclusions: string[];
}

export interface RepairPlanSnapshot {
  authorization: RepairAuthorization;
  slots: RepairSlot[];
  version: number;
  generated_at: string;
}

/**
 * `repair_snapshot` from `POST /api/runs/repair-preview`. Before planning, `plans` holds each execution role's
 * ceiling (`task:bulk_worker`, `task:critical_executor`, custom roles) and the milestone repair seat (`milestone:`),
 * each also per task domain (`task:<role>:<domain>`, `milestone:<domain>`); a planned node is held to the plan of
 * its own role and domain and may narrow it. A launch submits this object unchanged.
 */
export interface RepairSnapshot {
  version: number;
  workspace: WorkspaceIdentity;
  allow_repair_effort_step_up: boolean;
  lineup_digest: string;
  scenes_digest: string;
  plans: Record<string, RepairPlanSnapshot>;
}

export interface RepairPreviewRequest {
  lineup: WorkflowLineup;
  scenes?: SceneTable;
  /** Off unless the user ticks it; it never unlocks a pinned or node-chosen model. */
  allow_repair_effort_step_up?: boolean;
}

export interface RepairPreviewResponse {
  repair_snapshot: RepairSnapshot;
}

/**
 * `purpose` on repair-contract `role_invoked` / `role_completed`. Seat placement follows the purpose and node,
 * not the role: a `milestone_reviewer` call with `task_review` sits on the task's review seat. Older events have
 * no purpose and keep the role-based reading.
 */
export type RoleCallPurpose =
  | 'task_execute' | 'task_repair' | 'task_review' | 'task_scope_review'
  | 'milestone_repair' | 'milestone_review' | 'merge_conflict';

/** The repair state a node shows. A malformed review is `review_correction`, never a code failure or a pass. */
export type RepairNodePhase =
  | 'awaiting_review' | 'review_correction' | 'repairing' | 'upgrade_restricted' | 'passed' | 'human';

/** Launch fields for the confirmed repair path. Without both, the run keeps today's fixed-effort behaviour. */
export interface RepairLaunchConfirmation {
  allow_repair_effort_step_up?: boolean;
  /** The preview the user saw; required when the switch is on. */
  repair_snapshot?: RepairSnapshot;
}

/** 409 from a launch whose confirmed repair path changed; show `repair_snapshot` and ask again. */
export interface RepairPlanChangedResponse extends ApiErrorDetails {
  code: 'REPAIR_PLAN_CHANGED';
  repair_snapshot: RepairSnapshot;
}

export class RepairPlanChangedError extends ApiError {
  declare readonly data: RepairPlanChangedResponse;

  constructor(data: RepairPlanChangedResponse, message = 'Repair plan needs confirmation') {
    super(409, message, data);
    this.name = 'RepairPlanChangedError';
  }

  get snapshot(): RepairSnapshot {
    return this.data.repair_snapshot;
  }
}

export interface WorkflowRecommendation {
  mode: WorkflowMode;
  preset: string | null;
  lineup: WorkflowLineup | null;
  size: ProjectSize | null;
  reason_code: string;
  explanation_key: string;
  fallback: boolean;
  size_changed: boolean | null;
  explanation_codes: string[];
  substitutions: { role: string; preferred_provider: string; chosen_provider: string }[];
  /** Panelist providers that are not ready (a large project then skips the panel recommendation). */
  missing_panelists?: string[];
  /** The specialists a panel run consults, in order (absent in older sessions). */
  panelists?: PanelSpecialist[];
  /** The synthesizer's full model spec for an available panel recommendation. */
  panel_synthesizer?: CrossReviewSnapshot['synthesizer'] | null;
  /** Why the panel cannot be chosen at any project size (`panel_needs_two_models`); null when it can. */
  panel_blocked?: string | null;
  /** Date of the Arena boards the specialists were picked by; null when no ranking was used. */
  panel_ranking_as_of?: string | null;
  /** Saved team settings whose effort was not offered and was changed. */
  effort_changes?: EffortCorrection[];
  /** The plan flow for this RFC when launched as recommended with the lean switch on (absent in older sessions). */
  flow?: 'lean' | 'full';
  flow_reason?: string;
}

export interface RfcCheckHint {
  command: string;
  source: string;
}

export interface RfcCheckHintsResult {
  commands: RfcCheckHint[];
}

export interface RfcFormatRequest {
  markdown: string;
  model_spec: string;
  locale: Locale;
}

export interface RfcFormatResult {
  rfc_markdown: string;
  readiness: RfcReadinessResult;
  responding_model: string;
}

/** POST /api/guided/recommend: the chat's recommendation, for RFC text the user brought. */
export interface GuidedRecommendResult {
  recommendation: WorkflowRecommendation;
  readiness: RfcReadinessResult;
}

export type GuidedStage = 'setup' | 'blueprint' | 'build' | 'signoff';
export interface GuidedSession {
  schema_version: number;
  revision?: number;
  active_stage: GuidedStage;
  workspace_path: string | null;
  brainstorm: {
    messages: BrainstormMessage[];
    checklist: ChecklistItem[];
    latest_rfc_draft: string;
    selected_l0_model: string | null;
    has_online_draft: boolean;
    [key: string]: unknown;
  };
  workflow: {
    mode: WorkflowMode | null;
    lineup: WorkflowLineup;
    preset: string | null;
    panel_enabled: boolean;
    launch_request_id: string | null;
    [key: string]: unknown;
  };
  active_run_id: string | null;
  open_human_gate: { run_id: string; task_id: string | null } | null;
  open_drawer: { run_id: string; task_id: string } | null;
  [key: string]: unknown;
}

/** Workspace identity is read alongside the session and is separate from the saved document. */
export type GuidedSessionSnapshot = GuidedSession & { readonly workspace?: WorkspaceIdentity };

/** Object fields merge, arrays replace; null entries delete lineup map entries. */
export interface GuidedSessionPatch {
  schema_version?: number;
  active_stage?: GuidedStage;
  workspace_path?: string | null;
  brainstorm?: Partial<GuidedSession['brainstorm']>;
  workflow?: {
    mode?: WorkflowMode | null;
    preset?: string | null;
    panel_enabled?: boolean;
    launch_request_id?: string | null;
    lineup?: {
      roles?: Record<string, string | null>;
      model_overrides?: Record<string, string | null>;
    } & Pick<WorkflowLineup, 'size' | 'customized' | 'budget'>;
    [key: string]: unknown;
  };
  active_run_id?: string | null;
  open_human_gate?: GuidedSession['open_human_gate'];
  open_drawer?: GuidedSession['open_drawer'];
  [key: string]: unknown;
}

export interface L0ModelOption {
  provider: string;
  model: string;
  effort: string;
  spec: string;
  label: string;
  /** Formatting hosts can attach the matching model catalog entry's tier by model ID. */
  cost_tier?: ModelCatalogEntry['cost_tier'];
  /** The L0 endpoint lists ready models. A caller can mark a known-unavailable option as false. */
  ready?: boolean;
}
export interface L0ModelsResult {
  models: L0ModelOption[];
  auto_selected: string | null;
}

export interface EditableVenvWarning {
  venv_dir: string;
  source: string;
  target: string;
}

export interface WorktreePresetCandidates {
  shared_dirs: string[];
  copy_files: string[];
}

export interface WorktreePresetsResponse {
  workspace: WorkspaceIdentity;
  config_path: string;
  explicit: boolean;
  shared_dirs: string[];
  copy_files: string[];
  effective_shared_dirs: string[];
  candidates: WorktreePresetCandidates;
  missing_shared_dirs: string[];
  missing_copy_files: string[];
  editable_venv_warnings: EditableVenvWarning[];
}

export interface UpdateWorktreePresetsInput {
  shared_dirs: string[];
  copy_files: string[];
}

export type RunStatus = 'PENDING' | 'PLANNING' | 'RUNNING' | 'PAUSED' | 'WAITING_HUMAN'
  | 'READY_FOR_FINAL_GATE' | 'COMPLETED' | 'FAILED' | 'SUPERSEDED';
export interface RunLineageFields {
  parent_run_id: string | null;
  base_ref: string | null;
  start_sha: string | null;
  result_sha: string | null;
  launch_request_id?: string | null;
  archived_at?: number | null;
  archive_reason?: string | null;
}
export type LineageRunListItem = Omit<RunListItem, 'status'> & RunLineageFields & { status: RunStatus | (string & {}) };
export type LineageRunSnapshot = Omit<RunSnapshot, 'run'> & {
  run: (Record<string, unknown> & RunLineageFields & { status?: RunStatus | (string & {}) }) | null;
};

export type SceneDomain = 'backend' | 'frontend' | 'copy';
export type SceneId =
  | 'backend_core'
  | 'backend_bulk'
  | 'frontend_core'
  | 'frontend_bulk'
  | 'copy_core'
  | 'copy_bulk';
export const SCENE_IDS: readonly SceneId[] = [
  'backend_core',
  'backend_bulk',
  'frontend_core',
  'frontend_bulk',
  'copy_core',
  'copy_bulk',
];
export interface SceneSlots {
  review: string[];
  execute: string[];
}
export type SceneTable = Record<SceneId, SceneSlots>;

export interface UpgradeQuery {
  lineup: Pick<WorkflowLineup, 'roles' | 'model_overrides'>;
  panelists?: GuidedLaunchRunRequest['panelists'];
  scenes?: SceneTable;
  expected_workspace?: WorkspaceIdentity;
}

export interface UpgradePrice {
  input_per_1m: number;
  output_per_1m: number;
  cached_input_per_1m: number;
}

export type UpgradeScope = 'run_only' | 'project_role' | 'project_fallback' | 'device_scene';
export type UpgradeSlotStatus = 'applied' | 'pending' | 'failed';

export interface UpgradeSlot {
  kind: 'role' | 'panelist' | 'scene' | 'fallback';
  id: string;
  from_spec: string;
  to_spec: string;
  scope?: UpgradeScope;
  slot_id?: string;
  original_fingerprint?: string;
}

export interface UpgradeSlotResult {
  slot_id: string;
  scope?: UpgradeScope;
  status: UpgradeSlotStatus;
  error?: string;
}

export interface ModelUpgrade {
  fingerprint: string;
  provider: string;
  from_model: string;
  to_model: string;
  from_label: string;
  to_label: string;
  availability: 'provider_list' | 'feed';
  price_from: UpgradePrice | null;
  price_to: UpgradePrice | null;
  slots: UpgradeSlot[];
}

export interface UpgradeReply {
  upgrades: ModelUpgrade[];
  refreshing: boolean;
  workspace?: WorkspaceIdentity;
  workspace_generation?: number;
}
export interface Selection { fingerprints: string[] }
export interface ProjectSelection extends Selection { expected_workspace: WorkspaceIdentity }
export interface SlotSelection { selected_slot_ids: string[]; expected_workspace: WorkspaceIdentity }
export interface ProjectResult { changed: string[]; skipped?: string; results?: UpgradeSlotResult[] }
export interface BackgroundRefreshResult { ok: true; started: boolean }

export interface SceneTargetOption {
  provider: string;
  model: string;
  label: string;
  family: string;
  efforts: string[];
  default_effort: string;
}
export interface SceneAdjustment {
  scene: SceneId;
  slot: 'review' | 'execute';
  before: string;
  after: string;
  reason: string;
}
export interface SceneModeResponse {
  state: 'unset' | 'on' | 'off';
  customized: boolean;
  eligible: boolean;
  usable_models: number;
  families: number;
  min_models: number;
  min_families: number;
  recommended: {
    table: SceneTable;
    sources: Record<string, { review: string; execute: string }>;
    ranking_as_of: string | null;
  };
  table: SceneTable;
  /** Validated custom table before readiness filtering and effort normalization. */
  saved_table?: SceneTable | null;
  adjustments: SceneAdjustment[];
  options: SceneTargetOption[];
}
export function emptySceneTable(): SceneTable {
  return {
    backend_core: { review: [], execute: [] },
    backend_bulk: { review: [], execute: [] },
    frontend_core: { review: [], execute: [] },
    frontend_bulk: { review: [], execute: [] },
    copy_core: { review: [], execute: [] },
    copy_bulk: { review: [], execute: [] },
  };
}
function demoSceneModeResponse(state: 'unset' | 'on' | 'off' = 'off'): SceneModeResponse {
  return {
    state,
    customized: false,
    eligible: false,
    usable_models: 0,
    families: 0,
    min_models: 4,
    min_families: 2,
    recommended: { table: emptySceneTable(), sources: {}, ranking_as_of: null },
    table: emptySceneTable(),
    adjustments: [],
    options: [],
  };
}

export type GuidedLaunchRunRequest = Omit<LaunchRunRequest, 'role_providers' | 'model_overrides'> & ({
  lineup: WorkflowLineup;
  role_providers?: never;
  model_overrides?: never;
  /** False switches a small run back to the full flow for this run only; absent means on. */
  lean_flow?: boolean;
  criterion_bindings?: CriterionBindingInput[];
  scenes?: SceneTable;
} & RepairLaunchConfirmation | {
  lineup?: never;
  role_providers?: Record<string, string>;
  model_overrides?: Record<string, string>;
  lean_flow?: never;
  criterion_bindings?: never;
  scenes?: never;
  allow_repair_effort_step_up?: never;
  repair_snapshot?: never;
}) & {
  launch_request_id?: string;
  preset?: string | null;
  unattended?: UnattendedOverrides & UnattendedConfirmation;
  locale?: 'zh' | 'en';
  subscription_only?: boolean;
  approval_policy?: ApprovalPolicyInput;
  review_separation?: ReviewSeparationPolicy;
  panelists?: readonly Pick<PanelSpecialist, 'id' | 'provider' | 'model'>[];
  cross_review?: boolean;
  cross_review_snapshot?: CrossReviewSnapshot;
  /** True stops the run with a `plan_signoff` decision once the plan is ready; absent means it starts right away. */
  pause_after_plan?: boolean;
};
export type RoleReadinessReason = 'not_installed' | 'not_authenticated' | 'missing_key' | 'unknown';

/** A role whose primary provider cannot run, with the applicable remediation detail. */
export interface LaunchNotReadyEntry {
  role: string;
  provider: string;
  reason: RoleReadinessReason;
  login_cmd: string | null;
  api_key_env: string | null;
}

/** A role that can use a ready fallback. */
export interface RoleFallbackWarning extends LaunchNotReadyEntry {
  code: 'role_fallback_only';
  fallback: string;
}

type LaunchWarnings = { warnings?: RoleFallbackWarning[] };

export type StartRunResult = LaunchWarnings & { recommendation_not_saved?: boolean; session_revision?: number } & (
  | { run_id: string; daemon_pid: number; status: 'STARTED'; reused?: false }
  | { run_id: string; daemon_pid: null; status: string; reused: true }
);

export type RunTaskTestStatus = 'passed' | 'failed' | 'not_run' | 'not_configured';

export interface RunTaskDetail {
  run_id: string;
  task_id: string;
  milestone_id: string;
  title: string;
  tier: string;
  status: string;
  summary: string;
  attempts: number;
  test_status: RunTaskTestStatus;
  provider: string | null;
  model: string | null;
  elapsed_sec: number;
  cost_usd: number;
  changed_files: string[];
  review_verdict: string | null;
}

export interface ResolveRunTaskRequest {
  taskId: string;
  choice: RunDecision;
  note?: string;
}

export interface ResolveRunTaskResult {
  ok: true;
  run_id: string;
  task_id: string;
  status: string;
}

export type FinalizeAction = 'approve' | 'revise' | 'rollback';

export interface DirtyWorktreeEntry {
  path: string;
  status: 'modified' | 'untracked';
}

export interface StashedWorktreeInfo {
  stash_sha: string;
  message: string;
  files: string[];
}

export interface RestoreStashResult {
  ok: true;
  restored: true;
  stash_sha: string;
}

export interface FinalizeRequest {
  action: FinalizeAction;
  reviewed_merge_sha?: string;
  unattended?: UnattendedConfirmation;
  /** Required (non-blank) for `revise`. */
  note?: string;
  /** When true, safely stash uncommitted changes before approving and merging. */
  stash_dirty?: boolean;
  /** When true, a lineage approval answers 202 and integrates and gates in the background. */
  background?: boolean;
}

export interface FinalizeResult {
  ok: true;
  run_id: string;
  action: FinalizeAction;
  status: string;
  backup_tag: string | null;
  base_branch: string;
  base_head: string | null;
  /** approve */
  merged_commit?: string;
  changed_files?: string[];
  reintegrated?: boolean;
  gates?: GateCommandResult[];
  stashed?: StashedWorktreeInfo | null;
  /** rollback */
  restored_to?: string;
  /** revise */
  revisions_path?: string;
  revision_run_id?: string;
  revision_status?: string;
  daemon_pid?: number;
}

export interface GateCommandResult {
  command: string;
  passed: boolean;
  exit_code: number;
  stdout?: string;
  stderr?: string;
  /** Background approvals report the bounded output tail instead of full streams. */
  output_tail?: string;
  /** Why the command could not start; absent when it ran and returned an exit code. */
  environment_error?: string;
  duration_sec: number;
}

/** The 202 answer of a background approval: the work continues on the server. */
export interface FinalizeAccepted {
  ok: true;
  run_id: string;
  action: 'approve';
  status: string;
  approval: { approval_id: string; state: 'running'; phase: 'integrating' | 'gating'; started_at: number; result_sha: string };
}

export interface RunApprovalGate {
  index: number;
  total: number;
  command: string;
  log_key: string;
  timeout_sec: number;
  started_at: number;
  event_id: number;
}

export type RunApproval =
  | { approval_id: string; state: 'running'; started_at: number; result_sha: string;
    phase: 'integrating' | 'gating'; gate?: RunApprovalGate | null }
  | { approval_id: string; state: 'succeeded'; started_at?: number; result_sha?: string; result: FinalizeResult }
  | { approval_id: string; state: 'failed'; started_at?: number; result_sha?: string;
    code: string; error: string; details?: Record<string, unknown> }
  | { approval_id: string; state: 'interrupted'; started_at?: number; result_sha?: string;
    stashed?: StashedWorktreeInfo | null };

export interface RunApprovalResponse {
  run_id: string;
  approval: RunApproval | null;
}

export function isFinalizeAccepted(value: FinalizeResult | FinalizeAccepted): value is FinalizeAccepted {
  return isRecord((value as FinalizeAccepted).approval);
}

/** A recorded `gate_receipt` event: one command a gate suite ran. */
export interface GateReceipt {
  event_id: number;
  scope: 'task' | 'milestone' | 'merge' | 'final';
  target_id: string;
  command: string;
  exit_code: number;
  passed: boolean;
  duration_sec: number;
  output_tail: string;
  created_at: number;
  /** Why the command could not start; absent when it ran and returned an exit code. */
  environment_error?: string;
}

/** Tail of the live log of one running (or finished) gate command. */
export interface GateLiveLog {
  run_id: string;
  log_key: string;
  text: string;
  size: number;
  truncated: boolean;
  finished: boolean;
  exit_code: number | null;
}

/** The model call a live output read belongs to: one `role_invoked` event. */
export interface LiveOutputCall {
  id: number;
  artifact_key: string | null;
  role: string;
  model: string;
  task_id: string | null;
  milestone_id: string | null;
  started_at: number;
}

/** The next part of a model call's output so far; `offset` is where the following read starts. */
export interface LiveOutputChunk {
  /** null when the target has not started a model call yet. */
  call: LiveOutputCall | null;
  running: boolean;
  /** false when the call has no live output file (never had one, or it was removed after the call succeeded). */
  available: boolean;
  offset: number;
  text: string;
  eof: boolean;
  /** The read started over from the beginning; drop what was shown before. */
  reset: boolean;
  /** The output reached the recording limit; what came later was not recorded. */
  capped: boolean;
}

export interface HandoffNodeRef {
  kind: 'panel' | 'planner' | 'task' | 'milestone' | 'final_gate';
  id: string | null;
}

export interface HandoffInvocation {
  event_id: number;
  artifact_key: string | null;
  role: string;
  model: string;
  side: 'from' | 'to';
  created_at: number;
  status: string | null;
  duration_sec: number | null;
  /** Repair-contract calls only: what the call was for. A task review by `milestone_reviewer` stays on the task's review seat. */
  purpose?: RoleCallPurpose;
  call_id?: string;
}

export interface RunHandoff {
  /** `${from}>${to}`, for example "planner>task:T1". */
  id: string;
  from: HandoffNodeRef;
  to: HandoffNodeRef;
  /** Whether recorded events back this handoff. */
  recorded: boolean;
  event_ids: number[];
  at: number | null;
  invocations: HandoffInvocation[];
  /** null when no changed files were recorded. */
  changed_files: string[] | null;
  receipts: GateReceipt[];
  review: { verdict: string; summary: string; reviewer: string; event_id: number } | null;
  takeover: { status: string | null; holder: string | null };
  blocked_reason: string | null;
}

export interface RunHandoffsResponse {
  run_id: string;
  handoffs: RunHandoff[];
  /** Every gate receipt of the run, oldest first; absent from older servers. */
  receipts?: GateReceipt[];
}

export interface InFlightReviewInfo {
  status: 'running';
  target_id: string;
  role: string;
  call_id: string;
  started_at: number;
}

export interface InboxBriefingResponse {
  workspace: WorkspaceIdentity;
  workspace_key: string;
  inbox: InboxResponse;
  briefing: BriefingResponse;
}

export interface InboxItem extends OpenDecisionDetail {
  id: string;
  run_id: string;
  kind: AttentionCategory;
  severity: AttentionSeverity;
  title: string;
  message: string;
  target: {
    stage: 'build' | 'signoff';
    milestone_id: string | null;
    task_id: string | null;
  };
  created_at: number;
  decision_id?: string;
  policy_version?: number;
  in_flight_review?: InFlightReviewInfo | null;
  limit?: RunLimitAttention;
  /** Absent from older servers. */
  blocked?: BlockedScope;
}

export interface InboxResponse {
  window: number;
  items: InboxItem[];
}

export interface BriefingCursor {
  event_id: number;
  at: number;
}

export interface BriefingCounts {
  run_completed: number;
  run_failed: number;
  run_paused: number;
  run_resumed: number;
  milestones_passed: number;
  milestones_rejected: number;
  tasks_passed: number;
  tasks_failed: number;
  tasks_escalated: number;
  gate_passed: number;
  gate_failed: number;
  decisions_resolved: number;
  /** Phase 11: completed failure diagnoses, a person's and the engine's retries, and the rest of that trail. */
  diagnoses?: number;
  failure_actions?: number;
  failure_actions_auto?: number;
  diagnosis_activity?: number;
  other: number;
}

export type BriefingNotableType =
  | 'run_completed'
  | 'run_failed'
  | 'run_paused'
  | 'milestone_rejected'
  | 'task_failed'
  | 'task_escalated'
  | 'gate_failed'
  | 'limit_reached'
  | 'task_scope_extended'
  | 'gate_timeout_extended';

export interface BriefingNotableEvent {
  event_id: number;
  type: BriefingNotableType | (string & {});
  kind: string;
  created_at: number;
  milestone_id: string | null;
  task_id: string | null;
  message: string;
  exit_code: number | null;
  /** Why the gate command could not start; only present on an environment-error receipt. */
  environment_error?: string;
  limit?: RunLimitReached;
}

export interface BriefingRunDigest {
  run_id: string;
  status: string;
  since: BriefingCursor;
  event_count: number;
  first_event_id: number;
  last_event_id: number;
  first_event_at: number;
  last_event_at: number;
  counts: BriefingCounts;
  notable_total: number;
  notable: BriefingNotableEvent[];
  waiting: InboxItem[];
  has_failure: boolean;
  has_waiting: boolean;
  target: { stage: 'build' | 'signoff' };
  human_interventions?: HumanInterventions;
}

export interface BriefingResponse {
  window: number;
  cursor: BriefingCursor | null;
  has_attention: boolean;
  runs: BriefingRunDigest[];
}

export interface BriefingSeenResponse {
  cursor: BriefingCursor;
  run_id: string | null;
}

export interface RelayTimelineCall {
  event_id: number;
  artifact_key: string | null;
  role: string;
  model: string;
  task_id: string | null;
  milestone_id: string | null;
  start: number;
  end: number | null;
  duration_sec: number | null;
  open: boolean;
  status: string | null;
}

export interface RelayTimelineLane {
  model: string;
  bars: RelayTimelineCall[];
}

export interface RelayTimelineResponse {
  run_id?: string;
  calls: number;
  lanes: RelayTimelineLane[];
  range: { start: number; end: number } | null;
}

export interface ArtifactText {
  text: string;
  truncated: boolean;
  bytes: number;
}

export interface PanelTraceCitation {
  raw: string;
  path: string;
  found: boolean;
}

export type PanelTraceProposalKind = 'finding' | 'recommendation' | 'risk';

export type PanelTraceReviewEvidence =
  | { source: 'repo'; location: string; quote: string }
  | { source: 'rfc' | 'report'; quote: string };

export interface PanelTracePeerReview {
  reviewer_member_id: string;
  reviewer_model: string;
  proposal_id: string;
  verdict: 'endorse' | 'challenge';
  reason: string;
  evidence: PanelTraceReviewEvidence[];
}

export interface PanelTraceCrossReviewDiagnostic {
  reviewer_member_id: string;
  reviewer_model: string;
  proposal_id: string | null;
  code: 'malformed' | 'unknown_proposal_id' | 'self_review' | 'missing_evidence'
    | 'evidence_not_in_sources' | 'code_content_unverified';
  text: string;
}

export interface PanelTraceProposal {
  id: string;
  kind: PanelTraceProposalKind;
  text: string;
  citations: PanelTraceCitation[];
  peer_reviews?: PanelTracePeerReview[];
  cross_review_diagnostics?: PanelTraceCrossReviewDiagnostic[];
}

export interface PanelTraceMember {
  member_id: string;
  perspective: string;
  provider: string;
  model: string;
  ok: boolean;
  error: string;
  structured: boolean;
  report_file: string;
  proposals: PanelTraceProposal[];
  peer_reviews?: PanelTracePeerReview[];
  cross_review_diagnostics?: PanelTraceCrossReviewDiagnostic[];
}

export type PanelDecisionRule =
  | 'code_truth_and_security'
  | 'simplicity'
  | 'ux_refinement'
  | 'project_rule'
  | 'unspecified';

export interface PanelTraceTurnedDown {
  proposal_id: string;
  reason: string;
}

export interface PanelTraceInvalidReference {
  proposal_id: string;
  role: 'adopted' | 'turned_down' | 'conflict';
}

export interface PanelTraceDecision {
  id: string;
  topic: string;
  decision: string;
  rule: PanelDecisionRule;
  rule_text: string;
  adopted: string[];
  turned_down: PanelTraceTurnedDown[];
  invalid_references: PanelTraceInvalidReference[];
  disagreement: boolean;
}

export type PanelTraceDecisionStatus = 'valid' | 'invalid_references' | 'missing' | 'malformed';

export interface PanelTrace {
  version: 1;
  decisions_status: PanelTraceDecisionStatus;
  decisions_valid: boolean;
  decisions_error: string;
  members: PanelTraceMember[];
  decisions: PanelTraceDecision[];
  proposal_count: number;
  decision_count: number;
  disagreement_count: number;
  cross_review?: { enabled: boolean; skipped_reason?: 'insufficient_models' };
  cross_review_diagnostics?: PanelTraceCrossReviewDiagnostic[];
}

export interface RunPanelTraceResponse {
  run_id: string;
  has_panel: boolean;
  has_trace: boolean;
  trace: PanelTrace | null;
  reports: Record<string, ArtifactText | null>;
  master_spec: ArtifactText | null;
}

export interface RunArtifactResponse {
  run_id: string;
  artifact_key: string;
  prompt: ArtifactText | null;
  output: ArtifactText | null;
}

export interface CriterionBindingInput {
  criterion_index: number;
  criterion_text: string;
  gate_commands: string[];
  source: 'human_confirmed' | 'human_edited';
}

export interface ProposeBindingsResponse {
  criteria: { index: number; text: string }[];
  commands: string[];
  bindings: (Omit<CriterionBindingInput, 'source'> & { source: 'model_proposed' })[];
  status: 'proposed' | 'no_criteria' | 'no_commands' | 'unavailable' | 'failed';
  model: string | null;
  error: string | null;
}

/** Model translations of a run's task and criterion text, cached per run on the server. */
export interface RunTranslationsResponse {
  status: 'complete' | 'partial' | 'unavailable' | 'failed';
  translations: Record<string, string>;
  model: string | null;
  error: string | null;
}

export interface ConfirmCriterionBindingResponse {
  ok: true;
  run_id: string;
  binding: CriterionBindingInput & { criterion_id: string; confirmed: true };
}

export interface EvidenceCriterion {
  index: number;
  text: string;
  state: 'receipt' | 'files_only' | 'not_linked' | 'bound_not_run';
  source?: 'binding' | 'citation' | null;
  binding?: { gate_commands: string[]; source: string; confirmed: boolean; via: 'launch' | 'event' } | null;
  proposal?: { gate_commands: string[]; source: 'model_proposed' } | null;
  missing_commands?: string[];
  result: 'passed' | 'failed' | 'environment_error' | null;
  receipts: GateReceipt[];
  files: string[];
}

export interface RunEvidenceResponse {
  run_id: string;
  rfc_available: boolean;
  criteria: EvidenceCriterion[];
  run_level_receipts: GateReceipt[];
  file_tasks?: Record<string, string[]>;
  run_level_files?: string[];
  summary: {
    criteria: number; passed: number; failed: number; files_only: number; not_linked: number; receipts: number;
    bound_not_run?: number; proposals?: number;
    /** Receipts that could not start because of the environment; absent from older servers, read as 0. */
    environment_error?: number;
  };
  task_summaries?: Record<string, string>;
}

/** Why a changed file is ranked where it is: its marks, then one category reason. */
export type RunDiffReason =
  | { kind: 'review_flagged'; source: 'task' | 'milestone'; id: string }
  | { kind: 'reworked'; task_id: string }
  | { kind: 'reworked'; milestone_id: string; round: number }
  | { kind: 'core_task'; task_id: string }
  | { kind: 'docs' }
  | { kind: 'test' }
  | { kind: 'routine' };

export interface RunDiffLine {
  type: 'context' | 'add' | 'del';
  /** Line number in the old file; null on an added line. */
  old: number | null;
  /** Line number in the new file; null on a deleted line. */
  new: number | null;
  text: string;
  /** The server cut the line short. */
  clipped?: boolean;
}

export interface RunDiffHunk {
  old_start: number;
  old_lines: number;
  new_start: number;
  new_lines: number;
  header: string;
  lines: RunDiffLine[];
}

export interface RunDiffFile {
  path: string;
  status: 'added' | 'modified' | 'deleted';
  binary: boolean;
  additions: number;
  deletions: number;
  /** 1 (needs the most attention) to 5. */
  priority: number;
  reasons: RunDiffReason[];
  task_ids: string[];
  milestone_ids: string[];
  /** Null for a binary or deferred file; empty when the change has no hunk (mode or submodule only). */
  hunks: RunDiffHunk[] | null;
  /** Too large for the default response: read it with the `file` parameter. */
  deferred: boolean;
  /** A per-file read stopped at its line limit. */
  truncated: boolean;
}

export interface RunDiffTask {
  id: string;
  /** May be empty. */
  title: string;
}

/** A milestone of the run's plan with its tasks, both in plan order. */
export interface RunDiffMilestone {
  id: string;
  /** May be empty. */
  title: string;
  tasks: RunDiffTask[];
}

/** One run's own changes, from its start commit to its result commit. */
export interface RunDiffResponse {
  run_id: string;
  base_sha: string;
  head_sha: string;
  totals: { files: number; additions: number; deletions: number };
  files: RunDiffFile[];
  /** The plan's milestones in order, which the by-task view groups and sorts by; also in a per-file response. */
  milestones: RunDiffMilestone[];
}

/** A task's models chosen by hand for this run; null uses the default. Written as `provider:model@effort`, maybe `+speed`. */
export interface NodeModelsTask {
  id: string;
  title: string;
  milestone_id: string;
  status: string;
  editable: boolean;
  execute_model: string | null;
  review_model: string | null;
}

/** A milestone's review and fix models chosen by hand for this run; null uses the default. */
export interface NodeModelsMilestone {
  id: string;
  title: string;
  status: string;
  editable: boolean;
  review_model: string | null;
  fix_model: string | null;
}

/** `GET /api/runs/{id}/node-models`; the PUT answers with the same body after it saved. */
export interface NodeModelsResponse {
  run_id: string;
  /** False while the run is finished or replaced; every node is then read-only too. */
  editable: boolean;
  tasks: NodeModelsTask[];
  milestones: NodeModelsMilestone[];
  /** Execution and fix models come from `execute`, both kinds of review model from `review`. */
  options: { execute: SceneTargetOption[]; review: SceneTargetOption[] };
}

/** One node's whole choice; both of its model keys are always sent. */
export type PutNodeModelRequest =
  | { node_kind: 'task'; target_id: string; execute_model: string | null; review_model: string | null }
  | { node_kind: 'milestone'; target_id: string; review_model: string | null; fix_model: string | null };

export type ReviewSeparationPolicy = 'relaxed' | 'default' | 'strict';

export interface ReviewSeparationConflict {
  node_id: string;
  kind: 'self_review' | 'cross_node' | 'unsatisfiable';
  detail: string;
  suggestions: string[];
}

export interface ReviewSeparationPreview {
  policy: ReviewSeparationPolicy;
  active: boolean;
  conflicts: ReviewSeparationConflict[];
  alternatives: Record<string, string[]>;
  disabled_reasons: Record<string, Record<string, string>>;
}

export interface GraphValidateReviewSeparation {
  policy: ReviewSeparationPolicy;
  evaluated: boolean;
  nodes: Array<{
    node_id: string;
    upstream_writers: string[];
    status: 'unrestricted' | 'unknown' | 'conflict' | 'ok';
  }>;
}

export type NodeModelChanges = Record<string, Partial<Record<'execute_model' | 'review_model' | 'fix_model', string | null>>>;
type GraphValidationResponse = GraphValidationResult & { review_separation?: GraphValidateReviewSeparation };

export type RevisionResult = FinalizeResult & LaunchWarnings & {
  unattended?: PhaseBudget;
  action: 'revise'; status: 'SUPERSEDED'; revisions_path: string;
  revision_run_id: string; revision_status: string; daemon_pid: number;
  approval_policy?: ApprovalPolicySnapshot;
};
export type RollbackMode = 'revert_revision' | 'abandon_all' | 'undo';
export interface RollbackResult {
  ok: true;
  run_id: string;
  mode: RollbackMode;
  status: 'PAUSED';
  restored_to: string;
  base_branch: string;
  base_head: string;
}
export interface StopAndReplanResult {
  ok: true;
  status: 'SUPERSEDED';
  run_id: string;
  failed_tasks: Record<string, unknown>[];
  last_errors: Record<string, string>;
  current_sha: string;
  run_summary: string;
  approval_policy?: ApprovalPolicySnapshot;
}
export interface ArchiveRunResult {
  ok: true;
  run_id: string;
  status: RunStatus | (string & {});
  archived_at: number | null;
  archive_reason?: string | null;
}
export type ApprovalSuccessResult = FinalizeResult & {
  action: 'approve'; status: 'COMPLETED'; merged_commit: string; changed_files: string[];
};
/** Approval keeps the server's 409 conflict and gate details distinct from success. */
export type ApproveAndMergeResult =
  | { kind: 'merged'; result: ApprovalSuccessResult & { reintegrated?: false } }
  | { kind: 'reintegrated'; result: ApprovalSuccessResult & { reintegrated: true; gates: GateCommandResult[] } }
  | { kind: 'conflict'; error: ApiError; conflicts: string[]; base_head: string }
  | { kind: 'gate_failed'; error: ApiError; gates: GateCommandResult[] }
  | { kind: 'dirty_worktree'; error: ApiError; dirty_files: string[]; dirty_entries: DirtyWorktreeEntry[] };

const DEMO_DOCTOR_LATENCY_MS = 5000;
export const DEFAULT_START_RUN_TIMEOUT_MS = 60_000;
const CREDENTIAL_KEYS = ['GEMINI_API_KEY', 'DEEPSEEK_API_KEY', 'OPENAI_API_KEY', 'OPENCODE_API_KEY', 'ANTHROPIC_API_KEY'] as const;

// Representative rows from the server's built-in catalog.
const DEMO_PRICING: PricingStatusResponse = {
  models: [
    { model: 'claude-sonnet-4-6', input_per_1m: 3, output_per_1m: 15, cached_input_per_1m: 0.3, source: 'builtin' },
    { model: 'deepseek-flash', input_per_1m: 0.3, output_per_1m: 1.2, cached_input_per_1m: 0.006, source: 'builtin' },
    { model: 'gpt-4o', input_per_1m: 2.5, output_per_1m: 10, cached_input_per_1m: 1.25, source: 'builtin' },
  ],
  cache: {
    path: '',
    fetched_at: null,
    age_sec: null,
    stale: true,
    refresh_interval_hours: 24,
    auto_sync: false,
    source_url: '',
  },
  custom_path: '',
};

function maskCredential(value: string): string {
  const characters = Array.from(value);
  const masked = characters.length <= 8
    ? '••••'
    : `${characters.slice(0, 4).join('')}••••${characters.slice(-4).join('')}`;
  return masked.includes(value) ? '****' : masked;
}

function toRoleConfig(role: WireRoleConfig): RoleConfig {
  return {
    ...role,
    fallback: role.fallback.map((target) =>
      typeof target === 'string' ? target : `${target.provider}:${target.model}`,
    ),
  };
}

function toPricingStatus({ cache, ...catalog }: WirePricingStatusResponse): PricingStatusResponse {
  const fetchedAt = cache.fetched_at;
  // The M2 API reports Unix seconds. Studio consumes an ISO timestamp.
  return {
    ...catalog,
    cache: { ...cache, fetched_at: typeof fetchedAt === 'number' ? new Date(fetchedAt * 1000).toJSON() : fetchedAt },
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isRepairPlanChangedResponse(data: ApiErrorDetails | undefined): data is RepairPlanChangedResponse {
  if (data?.code !== 'REPAIR_PLAN_CHANGED') return false;
  const snapshot = (data as { repair_snapshot?: unknown }).repair_snapshot;
  return isRecord(snapshot) && Number.isInteger(snapshot.version) && isRecord(snapshot.plans)
    && typeof snapshot.allow_repair_effort_step_up === 'boolean';
}

function isCrossReviewPlanChangedResponse(data: ApiErrorDetails | undefined): data is CrossReviewPlanChangedResponse {
  if (data?.code !== 'snapshot_missing' && data?.code !== 'ineligible' && data?.code !== 'plan_changed') {
    return false;
  }
  const { snapshot } = data;
  return snapshot === null || (
    isRecord(snapshot)
    && Number.isInteger(snapshot.planned_calls)
    && isRecord(snapshot.synthesizer)
    && typeof snapshot.synthesizer.provider === 'string'
    && typeof snapshot.synthesizer.model === 'string'
    && Array.isArray(snapshot.seats)
    && snapshot.seats.every((seat: unknown) => isRecord(seat)
      && typeof seat.id === 'string'
      && typeof seat.provider === 'string'
      && typeof seat.model === 'string'
      && typeof seat.effort === 'string')
  );
}

export interface NotificationChannelTestResult {
  channel: string;
  status: 'sent' | 'failed' | 'skipped';
  reason: string | null;
}

export interface NotificationsTestResponse {
  configured: boolean;
  reason?: string | null;
  channels: NotificationChannelTestResult[];
}

const DESKTOP_LOGIN_PATH = '/api/remote-auth/desktop-login';

/** Prefer the first nonempty query code, but strip every copy from both URL sections. */
export function extractLoginCode(href: string, name: 'desktop' | 'pair'): { code: string | null; cleanedHref: string } {
  let code: string | null = null;
  function strip(part: string, isHash = false): string {
    const start = part.indexOf('?');
    if (start < 0 && !isHash) return part;
    // Filter the original pairs so unrelated parameters keep their exact encoding.
    const pairs = part.slice(start + 1).split('&').filter((pair) => {
      const value = new URLSearchParams(pair).get(name);
      if (value === null) return true;
      if (value && !code) code = value;
      return false;
    });
    if (!pairs.length) return start < 0 ? '' : part.slice(0, start);
    return part.slice(0, start + 1) + pairs.join('&');
  }

  const hashAt = href.indexOf('#');
  const base = strip(hashAt < 0 ? href : href.slice(0, hashAt));
  const fragment = hashAt < 0 ? '' : href.slice(hashAt);
  if (fragment.length <= 1) return { code, cleanedHref: base + fragment };
  const hash = strip(fragment.slice(1), true);
  return { code, cleanedHref: hash ? `${base}#${hash}` : base };
}

/** Takes a one-time code out of the address, so that neither a reload nor later history entries keep it. */
export function takeLoginCodeFromUrl(name: 'desktop' | 'pair'): string | null {
  if (typeof window === 'undefined' || !window.location?.href || !window.history?.replaceState) return null;
  const { code, cleanedHref } = extractLoginCode(window.location.href, name);
  if (cleanedHref !== window.location.href) {
    window.history.replaceState(window.history.state ?? null, '', cleanedHref);
  }
  return code;
}

// Settings normalizes its hash before AppContent's init effect. Capture the launch
// code before React renders, without giving it to a discarded StrictMode render.
let launchDesktopCode: string | null = null;
try {
  launchDesktopCode = takeLoginCodeFromUrl('desktop');
} catch {
  // If history is blocked, let init retry and report the failure without blocking startup.
}

function takeDesktopCode(baseUrl: string): string | null {
  if (typeof window === 'undefined' || !window.location?.href) return null;
  const page = new URL(window.location.href);
  if (baseUrl && new URL(baseUrl, page).origin !== page.origin) return null;
  const code = launchDesktopCode ?? takeLoginCodeFromUrl('desktop');
  launchDesktopCode = null;
  return code;
}

export function runReportPath(id: string, locale?: 'en' | 'zh'): string {
  return `/api/runs/${encodeURIComponent(id)}/report${locale === 'zh' ? '?lang=zh' : ''}`;
}

async function withDeadline<T>(ms: number, request: (signal: AbortSignal) => Promise<T>): Promise<T> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const deadline = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(new Error('Request timed out'));
    }, ms);
  });
  try {
    return await Promise.race([request(controller.signal), deadline]);
  } finally {
    clearTimeout(timer);
  }
}

type HealthProbe =
  | { kind: 'ok'; health: Record<string, unknown> }
  | { kind: 'auth_required'; transportAllowed: boolean }
  | null;

export class BatonApiClient {
  mode: ApiMode = 'demo';
  health: Record<string, unknown> | null = null;
  authRequired = false;
  transportAllowed = true;
  remoteAuthInfo: RemoteAuthHealthInfo | null = null;
  private desktopExchangeFailed = false;
  private runEventsQuery = '';

  private readonly baseUrl: string;
  private demoBudgetProfile: BudgetProfile = 'balanced';
  private demoLimits: RunLimits = {
    max_invocations: 0,
    max_model_minutes: 0,
    max_reported_cost_usd: 0,
  };
  private demoDiagnosis: DiagnosisSettings = { auto_on_failure: true, auto_apply: false, model: null };
  private demoApprovalPolicy: ApprovalPolicySummary = { gates: gatesForPreset('smart_guard'), preset: 'smart_guard' };
  private readonly demoCredentials = new Map<string, string>();
  private demoCustomPricing = new Map<string, PricingModelEntry>();

  constructor(
    baseUrl = '',
    private readonly fetchImpl: typeof fetch = (...args) => globalThis.fetch(...args),
    private readonly runWorkspace?: WorkspaceIdentity,
    private readonly authLostListeners: Set<() => void> = new Set(),
  ) {
    this.baseUrl = baseUrl.replace(/\/+$/, '');
  }

  /** Subscribe to 401 AUTH_REQUIRED or 403 PLAINTEXT_LAN_DISABLED responses (shared across workspace clones). */
  subscribeAuthLost(listener: () => void): () => void {
    this.authLostListeners.add(listener);
    return () => { this.authLostListeners.delete(listener); };
  }

  /** True only when the server rejected the launch code as wrong, expired or already used. */
  get desktopLoginFailed(): boolean {
    return this.desktopExchangeFailed;
  }

  /** Bind Blueprint, run and Sign-Off requests to a verified project. */
  withRunWorkspace(workspace: WorkspaceIdentity): BatonApiClient {
    const client = new BatonApiClient(this.baseUrl, this.fetchImpl, workspace, this.authLostListeners);
    client.mode = this.mode;
    client.health = this.health;
    client.authRequired = this.authRequired;
    client.desktopExchangeFailed = this.desktopExchangeFailed;
    client.transportAllowed = this.transportAllowed;
    client.remoteAuthInfo = this.remoteAuthInfo;
    return client;
  }

  /** This client reading runs with only their recent events; older services still send all of them. */
  withRecentRunEvents(): BatonApiClient {
    // The run store is created before init() settles the mode, so share the live state instead of copying it.
    const client = Object.create(this) as BatonApiClient;
    client.runEventsQuery = '?events=recent';
    return client;
  }

  private notify(listeners: Set<() => void>) {
    for (const listener of listeners) {
      try { listener(); } catch { /* ignore listener errors */ }
    }
  }

  private publishHealth(probe: HealthProbe) {
    this.authRequired = probe?.kind === 'auth_required';
    this.transportAllowed = probe?.kind !== 'auth_required' || probe.transportAllowed;
    this.health = probe?.kind === 'ok' ? probe.health : null;
    const raw = this.health?.remote_auth;
    if (!this.authRequired) this.remoteAuthInfo = isRecord(raw) && typeof raw.enabled === 'boolean' ? {
      enabled: raw.enabled,
      is_remote: raw.is_remote === true,
      allow_remote_finalize: raw.allow_remote_finalize === true,
      allow_remote_launch: raw.allow_remote_launch === true,
    } : null;
    this.notify(this.healthListeners);
  }

  private initEpoch = 0;
  private healthEpoch = 0;
  private appliedHealth = 0;
  private readonly healthListeners = new Set<() => void>();

  subscribeHealth(listener: () => void) {
    this.healthListeners.add(listener);
    return () => { this.healthListeners.delete(listener); };
  }

  async init(): Promise<ApiMode> {
    const round = ++this.initEpoch;
    const epoch = ++this.healthEpoch;
    this.desktopExchangeFailed = false;
    try {
      const code = takeDesktopCode(this.baseUrl);
      if (code) await withDeadline(5000, signal => this.desktopLogin(code, signal));
    } catch (err) {
      // Only a rejected code means it expired; back-off, timeouts and outages leave the plain login page.
      if (round === this.initEpoch && err instanceof ApiError && err.status === 401) this.desktopExchangeFailed = true;
    }
    const probe = await withDeadline(1500, signal => this.probeHealthOutcome(signal)).catch(() => null);
    // Quota probes may supersede health data, but cannot cancel an authentication lock.
    if (round !== this.initEpoch || (epoch < this.appliedHealth && probe?.kind !== 'auth_required')) return this.mode;
    if (!probe && this.authRequired) return this.mode;
    this.appliedHealth = Math.max(this.appliedHealth, epoch);
    this.mode = probe ? 'local' : 'demo';
    this.publishHealth(probe);
    return this.mode;
  }

  async listPresets(): Promise<PresetItem[]> {
    if (this.mode === 'demo') {
      return PRESET_REGISTRY.map((graph) => {
        const requiredProviders = [...(graph.required_providers ?? [])];
        const missingProviders = requiredProviders.filter((provider) => !demoProviderHealth(provider).ok);
        return {
          ...presetToItem(graph),
          category: graph.category ?? 'general',
          required_providers: requiredProviders,
          cost_tier: graph.cost_tier ?? 'medium',
          inspired_by: graph.inspired_by ?? null,
          host_ready: missingProviders.length === 0,
          missing_providers: missingProviders,
        };
      });
    }
    const { presets } = await this.requestJson<{ presets: PresetItem[] }>('/api/presets');
    return presets;
  }

  async getPreset(id: string): Promise<WorkflowGraph> {
    if (this.mode === 'demo') {
      const preset = findPreset(id);
      if (!preset) throw new ApiError(404, `Unknown preset ID '${id}'`);
      return preset;
    }
    const { graph } = await this.requestJson<{ graph: WorkflowGraph }>(`/api/presets/${encodeURIComponent(id)}`);
    return graph;
  }

  validate(graph: WorkflowGraph, includeReviewSeparation = false): Promise<GraphValidationResponse> {
    return this.validateGraph(graph, includeReviewSeparation);
  }

  async validateGraph(graph: WorkflowGraph, includeReviewSeparation = false): Promise<GraphValidationResponse> {
    if (this.mode === 'demo') return validateGraph(graph);
    return this.requestJson('/api/graph/validate', {
      method: 'POST', body: includeReviewSeparation === true ? { graph, include_review_separation: true } : { graph },
    });
  }

  async simulate(graph: WorkflowGraph, scenario: Scenario): Promise<SimulationResult> {
    if (this.mode === 'demo') return simulateGraph(graph, scenario);
    return this.requestJson('/api/graph/simulate', { method: 'POST', body: { graph, scenario } });
  }

  async getRoles(signal?: AbortSignal): Promise<RolesConfigResponse | null> {
    return this.mode === 'demo' ? null : this.getRolesConfig(undefined, signal);
  }

  /** Only the configured provider names, without the checks behind the full roles config. */
  async getConfiguredProviders(signal?: AbortSignal): Promise<ConfiguredProvidersResponse | null> {
    return this.mode === 'demo' ? null : this.getRolesConfig('providers', signal);
  }

  /** Registers the provider display names a response carries, on its own field or on each provider. */
  private async readProviderNames<T extends Partial<ConfiguredProvidersResponse>>(
    path: string, write?: { method: 'POST'; body: object }, signal?: AbortSignal,
  ): Promise<T> {
    const order = beginProviderNames();
    const result = await this.requestJson<T>(path, write, signal);
    if (signal?.aborted) return result;
    registerProviderDisplayNames(result.provider_display_names, order);
    registerProviderDisplayNames(Object.fromEntries(
      Object.entries(result.providers ?? {}).map(([name, entry]) => [name, entry.display_name ?? '']),
    ), order);
    return result;
  }

  getRolesConfig(only: 'providers', signal?: AbortSignal): Promise<ConfiguredProvidersResponse>;
  getRolesConfig(only: 'defaults' | undefined, signal?: AbortSignal): Promise<RolesConfigResponse>;
  getRolesConfig(): Promise<RolesConfigResponse>;
  async getRolesConfig(only?: 'providers' | 'defaults', signal?: AbortSignal): Promise<RolesConfigResponse | ConfiguredProvidersResponse> {
    if (this.mode === 'demo') {
      return {
        ...structuredClone(DEMO_ROLES_CONFIG),
        budget_profile: this.demoBudgetProfile,
        limits: { ...this.demoLimits },
        policies: { approval_policy: structuredClone(this.demoApprovalPolicy) },
      };
    }
    const path = '/api/config/roles';
    if (only === 'providers') return this.readProviderNames<ConfiguredProvidersResponse>(path + '?providers=1', undefined, signal);
    const config = await this.readProviderNames<WireRolesConfigResponse>(only === 'defaults' ? path + '?catalog=0' : path, undefined, signal);
    if (config.workspace) config.unattended ??= { enabled: false, confirm_node_budget: true, use_recommended_limits: false };
    return {
      ...config,
      roles: Object.fromEntries(Object.entries(config.roles).map(([name, role]) => [name, toRoleConfig(role)])),
    };
  }

  async updateRolesConfig(body: RolesConfigUpdateRequest, expectedWorkspace?: WorkspaceIdentity): Promise<RolesConfigUpdateResult> {
    if (this.mode === 'local') {
      const payload = expectedWorkspace ? { ...body, expected_workspace: expectedWorkspace } : body;
      return this.requestJson('/api/config/roles', { method: 'POST', body: payload });
    }
    const policy = body.policies.approval_policy;
    const gates = typeof policy === 'string' ? gatesForPreset(policy) : normalizeGates(policy);
    this.demoApprovalPolicy = { gates, preset: derivePreset(gates) };
    return { policies: { approval_policy: structuredClone(this.demoApprovalPolicy) } };
  }

  async setBudgetProfile(profile: BudgetProfile, expectedWorkspace?: WorkspaceIdentity): Promise<BudgetConfigResponse> {
    if (this.mode === 'local') {
      const body = { budget_profile: profile, ...(expectedWorkspace && { expected_workspace: expectedWorkspace }) };
      return this.requestJson('/api/config/budget', { method: 'PUT', body });
    }
    this.demoBudgetProfile = profile;
    return { budget_profile: profile, model_catalog: structuredClone(DEMO_ROLES_CONFIG.model_catalog) };
  }

  async setRunLimits(limits: RunLimits): Promise<LimitsConfigResponse> {
    if (this.mode === 'local') {
      return this.requestJson('/api/config/limits', { method: 'PUT', body: limits });
    }
    this.demoLimits = { ...limits };
    return { limits: { ...limits }, config_path: DEMO_ROLES_CONFIG.config_path };
  }

  async updateRunLimits(
    changes: Partial<RunLimits>,
    expectedWorkspace?: WorkspaceIdentity,
  ): Promise<LimitsConfigResponse> {
    if (this.mode === 'local') {
      const body = expectedWorkspace ? { ...changes, expected_workspace: expectedWorkspace } : changes;
      return this.requestJson('/api/config/limits', { method: 'PATCH', body });
    }
    return this.setRunLimits({ ...this.demoLimits, ...changes });
  }

  async getDiagnosisConfig(): Promise<DiagnosisConfigResponse> {
    if (this.mode === 'local') return this.requestJson('/api/config/diagnosis');
    return { ...this.demoDiagnosis, config_path: DEMO_ROLES_CONFIG.config_path };
  }

  /** Writes the `[diagnosis]` settings; omitting `model` preserves the existing value. */
  async setDiagnosisConfig(
    { auto_on_failure, auto_apply, model }: DiagnosisSettings, expectedWorkspace?: WorkspaceIdentity,
  ): Promise<DiagnosisConfigResponse> {
    if (this.mode === 'local') {
      const body = {
        auto_on_failure,
        auto_apply,
        ...(model !== undefined && { model }),
        ...(expectedWorkspace && { expected_workspace: expectedWorkspace }),
      };
      return this.requestJson('/api/config/diagnosis', { method: 'PUT', body });
    }
    this.demoDiagnosis = {
      auto_on_failure,
      auto_apply,
      model: model !== undefined ? model : (this.demoDiagnosis.model ?? null),
    };
    return { ...this.demoDiagnosis, config_path: DEMO_ROLES_CONFIG.config_path };
  }

  testNotifications(): Promise<NotificationsTestResponse> {
    return this.requestJson('/api/notifications/test', { method: 'POST', body: {} });
  }

  async getPricing(): Promise<PricingStatusResponse> {
    if (this.mode === 'local') {
      return toPricingStatus(await this.requestJson<WirePricingStatusResponse>('/api/pricing'));
    }

    const models = [
      ...DEMO_PRICING.models.filter(({ model }) => !this.demoCustomPricing.has(model)),
      ...this.demoCustomPricing.values(),
    ].sort((left, right) => left.model.localeCompare(right.model));
    return structuredClone({ ...DEMO_PRICING, models });
  }

  async syncPricing(force = false): Promise<PricingSyncResponse> {
    if (this.mode === 'local') {
      const result = await this.requestJson<WirePricingSyncResponse>('/api/pricing/sync', {
        method: 'POST', body: { force },
      });
      return { ...result, catalog: toPricingStatus(result.catalog) };
    }

    const catalog = await this.getPricing();
    return { ok: true, fetched: false, skipped_fresh: true, model_count: catalog.models.length, error: null, catalog };
  }

  async saveCustomPricing(updates: CustomPricingUpdate): Promise<PricingStatusResponse> {
    if (this.mode === 'local') {
      const catalog = await this.requestJson<WirePricingStatusResponse>('/api/pricing/custom', {
        method: 'PUT', body: { updates },
      });
      return toPricingStatus(catalog);
    }

    const custom = new Map(this.demoCustomPricing);
    for (const [name, rates] of Object.entries(updates)) {
      const model = name.trim();
      if (!model) throw new ApiError(400, 'Custom pricing requires a non-empty model name.');
      if (rates === null) {
        custom.delete(model);
        continue;
      }

      const { input_per_1m, output_per_1m, cached_input_per_1m } = rates;
      if ([input_per_1m, output_per_1m, cached_input_per_1m].some((rate) => !Number.isFinite(rate) || rate < 0)) {
        throw new ApiError(400, `Invalid custom rates for '${model}'. Expected finite non-negative token rates.`);
      }
      custom.set(model, { model, input_per_1m, output_per_1m, cached_input_per_1m, source: 'custom' });
    }
    this.demoCustomPricing = custom;
    return this.getPricing();
  }

  async doctorRole(payload: DoctorRoleRequest): Promise<DoctorRoleResult> {
    if (this.mode === 'local') {
      return this.requestJson('/api/doctor/role', { method: 'POST', body: payload });
    }

    const roleName = payload.role?.trim() ?? '';
    const roleProvider = Object.hasOwn(DEMO_ROLES_CONFIG.roles, roleName)
      ? DEMO_ROLES_CONFIG.roles[roleName].provider
      : '';
    const prefix = payload.model?.trim().match(/^([^:]+):/)?.[1] ?? '';
    const modelProvider = roleProvider && Object.hasOwn(DEMO_ROLES_CONFIG.providers, prefix) ? prefix : '';
    const provider = payload.provider?.trim() || modelProvider || roleProvider;
    await new Promise<void>((resolve) => setTimeout(resolve, DEMO_DOCTOR_LATENCY_MS));
    return { ...demoProviderHealth(provider), latency_ms: DEMO_DOCTOR_LATENCY_MS };
  }

  async listCredentials(): Promise<CredentialStatus[]> {
    if (this.mode === 'local') return this.requestJson('/api/credentials');
    return CREDENTIAL_KEYS.map((key) => {
      const masked = this.demoCredentials.get(key);
      return {
        provider_key: key,
        configured: masked !== undefined,
        // Match the server's saved-credential status for the UI preview.
        source: masked === undefined ? 'none' : 'local_file',
        masked: masked ?? '',
      };
    });
  }

  /** Ask the key's service whether it accepts the stored key (one read-only request made by the local server). */
  async verifyCredential(providerKey: string): Promise<CredentialVerifyResult> {
    if (this.mode === 'local') {
      return this.requestJson('/api/credentials/verify', { method: 'POST', body: { provider_key: providerKey } });
    }
    return { provider_key: providerKey, status: 'unsupported', http_status: null, endpoint: '', reason: 'demo' };
  }

  async saveCredentials(updates: Record<string, string>): Promise<CredentialStatus[]> {
    if (this.mode === 'local') {
      return this.requestJson('/api/credentials', { method: 'POST', body: { updates } });
    }
    for (const key of CREDENTIAL_KEYS) {
      const value = updates[key];
      if (typeof value !== 'string' || value.includes('\0')) continue;
      if (value) this.demoCredentials.set(key, maskCredential(value));
      else this.demoCredentials.delete(key);
    }
    return this.listCredentials();
  }

  async checkRfc(rfcMarkdown: string): Promise<RfcReadinessResult> {
    if (this.mode === 'demo') return checkRfcReadiness(rfcMarkdown);
    return this.requestJson('/api/rfc/check', { method: 'POST', body: { rfc_markdown: rfcMarkdown } });
  }

  async getRfcCheckHints(): Promise<RfcCheckHintsResult> {
    if (this.mode === 'demo') return { commands: [] };
    return this.requestJson('/api/rfc/check-hints');
  }

  async formatRfc(req: RfcFormatRequest, signal?: AbortSignal): Promise<RfcFormatResult> {
    if (this.mode === 'demo') throw new ApiError(0, 'offline', { code: 'offline' });
    return this.requestJson('/api/rfc/format', { method: 'POST', body: { ...req, expected_workspace: this.runWorkspace } }, signal);
  }

  /**
   * `fallback` is the whole new try order as `provider:model`; the server accepts only targets the role already has.
   * `expected` is the primary this change was made from; the server refuses when the file has another one by now.
   */
  async updateRole(
    role: string, { fallback, ...payload }: {
      provider?: string; model?: string; fallback?: string[]; expected?: { provider: string; model: string };
    }, expectedWorkspace?: WorkspaceIdentity,
  ): Promise<RoleConfig> {
    const body = {
      ...payload,
      ...(fallback && { fallback: fallback.map((spec) => {
        const [provider, ...model] = spec.split(':');
        return { provider, model: model.join(':') };
      }) }),
      ...(expectedWorkspace && { expected_workspace: expectedWorkspace }),
    };
    const { role: updated } = await this.requestJson<{ role: WireRoleConfig }>(
      `/api/config/roles/${encodeURIComponent(role)}`,
      { method: 'PUT', body },
    );
    return toRoleConfig(updated);
  }

  async listRuns(): Promise<RunListItem[]> {
    if (this.mode === 'demo') return [];
    const { runs } = await this.requestJson<{ runs: RunListItem[] }>('/api/runs');
    return runs;
  }

  getInbox(): Promise<InboxResponse> {
    if (this.mode === 'demo') return Promise.resolve({ window: 20, items: [] });
    return this.requestJson('/api/inbox');
  }

  getBriefing(): Promise<BriefingResponse> {
    if (this.mode === 'demo') {
      return Promise.resolve({ window: 20, cursor: null, has_attention: false, runs: [] });
    }
    return this.requestJson('/api/briefing');
  }

  getInboxBriefing(): Promise<InboxBriefingResponse> {
    if (this.mode === 'demo') {
      return Promise.resolve({
        workspace: { path: 'demo', generation: 0 },
        workspace_key: 'demo',
        inbox: { window: 20, items: [] },
        briefing: { window: 20, cursor: null, has_attention: false, runs: [] },
      });
    }
    return this.requestJson('/api/inbox-briefing');
  }

  getBriefingRun<T = unknown>(runId: string): Promise<T> {
    if (this.mode === 'demo') {
      return Promise.resolve({ run_id: runId, scope_deferrals: [] } as T);
    }
    return this.requestJson(`/api/briefing?run_id=${encodeURIComponent(runId)}`);
  }

  markBriefingSeen(runId?: string, expectedWorkspace?: WorkspaceIdentity): Promise<BriefingSeenResponse> {
    if (this.mode === 'demo') {
      return Promise.resolve({ cursor: { event_id: 0, at: 0 }, run_id: runId ?? null });
    }
    return this.requestJson<BriefingSeenResponse>('/api/briefing/seen', {
      method: 'POST',
      body: { run_id: runId, ...(expectedWorkspace && { expected_workspace: expectedWorkspace }) },
    });
  }

  recordBriefingLeave(expectedWorkspace?: WorkspaceIdentity): void {
    if (this.mode !== 'local' || !expectedWorkspace) return;
    void this.fetchImpl(`${this.baseUrl}/api/briefing/seen`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ expected_workspace: expectedWorkspace }),
      keepalive: true,
    }).catch(() => {});
  }

  async getLatestRun(): Promise<RunSnapshot> {
    if (this.mode === 'demo') return { run: null, milestones: [], tasks: [], events: [], quotas: [], telemetry: null };
    return this.requestJson(`/api/runs/latest${this.runEventsQuery}`);
  }

  async getMergeTarget(runId: string): Promise<MergeTargetInfo> {
    if (this.mode === 'demo') return { project: 'demo', run_id: runId, base_ref: 'main', merge_sha: 'a'.repeat(40) };
    const workspace = this.runWorkspace ?? await this.requestJson<WorkspaceIdentity>('/api/workspace/info?identity=1');
    const { run, unattended } = await this.withRunWorkspace(workspace).getLineageRun(runId);
    return {
      project: workspace.path.split(/[\\/]/).pop() || workspace.path, run_id: runId,
      base_ref: run?.base_ref || null,
      merge_sha: (unattended ? unattended.merge_sha : run?.result_sha) || null,
      workspace,
    };
  }

  getRun(id: string): Promise<RunSnapshot> {
    return this.requestJson(`/api/runs/${encodeURIComponent(id)}${this.runEventsQuery}`);
  }

  /** Every scope deferral and plan check of the run, in order; older services send the whole snapshot. */
  getRunOverviewEvents(id: string): Promise<Pick<RunSnapshot, 'events'>> {
    return this.requestJson(`/api/runs/${encodeURIComponent(id)}?events=overview`);
  }

  listLineageRuns(): Promise<LineageRunListItem[]> {
    return this.listRuns() as Promise<LineageRunListItem[]>;
  }

  getLatestLineageRun(): Promise<LineageRunSnapshot> {
    return this.getLatestRun() as Promise<LineageRunSnapshot>;
  }

  getLineageRun(id: string): Promise<LineageRunSnapshot> {
    return this.getRun(id) as Promise<LineageRunSnapshot>;
  }

  async getRunReport(id: string, lang?: 'en' | 'zh'): Promise<string> {
    const query = lang ? `?lang=${encodeURIComponent(lang)}` : '';
    const { battle_report_markdown } = await this.requestJson<{ battle_report_markdown: string }>(
      runReportPath(id) + query,
    );
    return battle_report_markdown;
  }

  runReportUrl(id: string, locale?: 'en' | 'zh'): string {
    return this.baseUrl + this.workspaceRequestPath(runReportPath(id, locale));
  }

  async exportRunCase(
    runId: string,
    options: { title?: string; includeReviews?: boolean; anonymize?: boolean } = {},
  ): Promise<BatonCaseBundle> {
    const { buildOfficialStage1Case, parseAndValidateCaseBundle } = await import('../engine/caseReplay');
    let raw: unknown;
    if (this.mode === 'demo') {
      const bundle = buildOfficialStage1Case('en');
      raw = { ...bundle, title: options.title ?? bundle.title };
    } else {
      const query = new URLSearchParams();
      if (options.title !== undefined) query.set('title', options.title);
      query.set('include_reviews', options.includeReviews === false ? '0' : '1');
      query.set('anonymize', options.anonymize ? '1' : '0');
      raw = await this.requestJson<unknown>(`/api/runs/${encodeURIComponent(runId)}/case-export?${query}`);
    }

    const result = parseAndValidateCaseBundle(raw);
    if (!result.ok) throw new ApiError(502, result.errors.join(' '));
    return result.bundle;
  }

  /** Every real run starts with a launch request ID, so a retry after an uncertain result finds the same run. */
  async startRun(
    payload: GuidedLaunchRunRequest & { launch_request_id: string },
    timeoutMs = DEFAULT_START_RUN_TIMEOUT_MS,
  ): Promise<StartRunResult> {
    if (this.mode === 'demo') throw new ApiError(0, 'Not available in standalone demo');
    const controller = new AbortController();
    let timedOut = false;
    const timer = Number.isFinite(timeoutMs) && timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort();
        }, timeoutMs)
      : undefined;
    try {
      // Guided policy launches use the collection endpoint. Keep legacy requests on their original route.
      const path = payload.lineup && payload.subscription_only !== undefined ? '/api/runs' : '/api/runs/start';
      return await this.requestJson(path, { method: 'POST', body: payload }, controller.signal);
    } catch (error) {
      if (timedOut || (error instanceof Error && error.name === 'AbortError')) {
        throw new ApiError(408, 'Request timed out');
      }
      if (error instanceof ApiError && error.status === 409 && isCrossReviewPlanChangedResponse(error.data)) {
        throw new CrossReviewPlanChangedError(error.data, error.message);
      }
      if (error instanceof ApiError && error.status === 409 && isRepairPlanChangedResponse(error.data)) {
        throw new RepairPlanChangedError(error.data, error.message);
      }
      throw error;
    } finally {
      if (timer !== undefined) clearTimeout(timer);
    }
  }

  /** Read-only: the repair path a launch with this team would confirm. Creates no run and calls no model. */
  previewRepair(body: RepairPreviewRequest, signal?: AbortSignal): Promise<RepairPreviewResponse> {
    return this.requestJson('/api/runs/repair-preview', { method: 'POST', body }, signal);
  }

  startGuidedRun(payload: GuidedLaunchRunRequest & { launch_request_id: string }, timeoutMs?: number): Promise<StartRunResult> {
    return this.startRun(payload, timeoutMs);
  }

  controlRun(id: string, action: 'pause' | 'resume'): Promise<{
    run_id: string;
    status: string;
    daemon_pid?: number;
  }> {
    return this.requestJson(`/api/runs/${encodeURIComponent(id)}/control`, { method: 'POST', body: { action } });
  }

  /** Use a client bound to the displayed run's workspace for both legs of recovery. */
  async getRecovery(runId: string): Promise<RecoveryPlan> {
    if (!this.runWorkspace) throw new ApiError(409, 'Missing workspace', { code: 'WORKSPACE_CHANGED' });
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/recovery`);
  }

  async executeRecovery(runId: string, planId: string, locale?: Locale): Promise<RecoveryPlan> {
    if (!this.runWorkspace) throw new ApiError(409, 'Missing workspace', { code: 'WORKSPACE_CHANGED' });
    if (this.remoteAuthInfo?.is_remote) throw new ApiError(403, 'Desktop only');
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/recovery`, {
      method: 'POST', locale, body: { plan_id: planId, expected_workspace: this.runWorkspace },
    });
  }

  /** Reopen a FAILED run from its failed tasks and milestones; the optional fields carry a confirmed diagnosis action. */
  retryRun(id: string, body?: RetryRunRequest): Promise<RetryRunResult> {
    return this.requestJson(`/api/runs/${encodeURIComponent(id)}/retry`, { method: 'POST', body: body ?? {} });
  }

  async getRunHandoff(runId: string): Promise<RunHandoffResponse> {
    if (this.mode !== 'local') return { run_id: runId, handoff: null, failed_models: [], retry_models: [] };
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/handoff`);
  }

  /**
   * @example Update the worktree shown in the failure panel after preparing it.
   * const result = await client.postRunHandoff(runId, { action: 'prepare' });
   * if ('handoff' in result) setHandoff(result.handoff);
   */
  postRunHandoff(runId: string, body: PostRunHandoffRequest): Promise<PostRunHandoffResult> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/handoff`, { method: 'POST', body });
  }

  getRunDiagnosis(runId: string): Promise<RunDiagnosisResponse> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/diagnosis`);
  }

  startRunDiagnosis(runId: string, body: StartRunDiagnosisRequest): Promise<StartRunDiagnosisResult> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/diagnosis`, { method: 'POST', body });
  }

  sendDiagnosisChat(runId: string, body: DiagnosisChatRequest): Promise<DiagnosisChatResult> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/diagnosis/chat`, { method: 'POST', body });
  }

  resolveRun(id: string, decisionOrBody: RunDecision | ResolveRunRequest, note?: string): Promise<ResolveRunResult> {
    const body = typeof decisionOrBody === 'string' ? { decision: decisionOrBody, note } : decisionOrBody;
    return this.requestJson(`/api/runs/${encodeURIComponent(id)}/resolve`, { method: 'POST', body });
  }

  /** Saves the baseline and identifies decisions eligible for a separate resolution. */
  updateRunApprovalPolicy(runId: string, body: UpdateRunApprovalPolicyRequest): Promise<UpdateRunApprovalPolicyResult> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/approval-policy`, { method: 'POST', body });
  }

  getCliRegistry(signal?: AbortSignal): Promise<CliRegistry> {
    return this.requestJson('/api/cli-registry', undefined, signal);
  }

  /** The workspace this device sends with an organization-scoped Anthropic key; empty when unset. */
  async getAnthropicWorkspace(): Promise<{ workspace_id: string }> {
    if (this.mode !== 'local') return { workspace_id: '' };
    return this.requestJson('/api/anthropic-workspace');
  }

  async updateAnthropicWorkspace(workspaceId: string): Promise<{ workspace_id: string }> {
    if (this.mode !== 'local') return { workspace_id: workspaceId };
    return this.requestJson('/api/anthropic-workspace', { method: 'PUT', body: { workspace_id: workspaceId } });
  }

  getStudioSettings(): Promise<StudioSettings> {
    return this.requestJson('/api/studio-settings');
  }

  async getNotificationSettings(): Promise<NotificationSettingsResponse> {
    if (this.mode === 'local') return this.requestJson('/api/notifications/settings');
    return {
      enabled: true, desktop_toast: true, terminal_bell: true, on_waiting_human: true,
      on_ready_for_final_gate: true, on_failed: true, on_paused: true, on_long_cooldown_sec: 300,
      quiet_hours_enabled: false, quiet_hours_start: '22:00', quiet_hours_end: '08:00', quiet_hours_timezone: '',
      workspace: { path: '/demo', generation: 1 }, webhook_url_masked: '', server_timezone: 'UTC',
    };
  }

  async putNotificationSettings(patch: Partial<NotificationSettings>, expectedWorkspace: WorkspaceIdentity):
    Promise<NotificationSettingsResponse> {
    if (this.mode === 'demo') return { ...await this.getNotificationSettings(), ...patch };
    const { path, generation } = expectedWorkspace;
    return this.requestJson('/api/notifications/settings', {
      method: 'PUT', body: { ...patch, expected_workspace: { path, generation } },
    });
  }

  getRegressionSettings(): Promise<RegressionSettings> {
    return this.requestJson('/api/studio-settings/regression');
  }

  setRegressionAcceleration(enabled: boolean): Promise<RegressionSettings> {
    return this.requestJson('/api/studio-settings/regression', { method: 'PUT', body: { enabled } });
  }

  getPtyQuotaSettings(): Promise<PtyQuotaProbeSettings> {
    return this.requestJson('/api/studio-settings/pty-quota');
  }

  setPtyQuotaSettings(patch: Partial<PtyQuotaProbeSettings>): Promise<PtyQuotaProbeSettings> {
    return this.requestJson('/api/studio-settings/pty-quota', { method: 'PUT', body: patch });
  }

  getStudioStorage(): Promise<StudioStorage> {
    return this.requestJson('/api/studio-settings/storage');
  }

  /** Send one of the two; null goes back to the default. */
  updateStudioStorage(change: { default_workspace: string | null } | { data_dir: string | null }): Promise<StudioStorage> {
    return this.requestJson('/api/studio-settings/storage', { method: 'PUT', body: change });
  }

  /** Opens the system folder dialog on the computer that runs Studio. */
  pickFolder(): Promise<{ path: string | null }> {
    return this.requestJson('/api/studio-settings/storage/pick', { method: 'POST', body: {} });
  }

  openDataFolder(): Promise<{ path: string }> {
    return this.requestJson('/api/studio-settings/storage/open', { method: 'POST', body: {} });
  }

  updateStudioSettings(settings: Partial<StudioSettings>): Promise<StudioSettings> {
    return this.requestJson('/api/studio-settings', { method: 'PUT', body: settings });
  }

  restartStudio(): Promise<RestartStudioResult> {
    if (this.mode !== 'local') return Promise.resolve({ ok: true, restarting: true, port: 7860 });
    return this.requestJson('/api/studio/restart', { method: 'POST', body: {} });
  }

  async getSceneMode(): Promise<SceneModeResponse> {
    if (this.mode !== 'local') return demoSceneModeResponse('off');
    return this.requestJson('/api/scene-mode');
  }

  async updateSceneMode(body: { state: 'on' | 'off'; table?: SceneTable | null; expected_workspace?: WorkspaceIdentity }): Promise<SceneModeResponse> {
    if (this.mode !== 'local') return demoSceneModeResponse('off');
    return this.requestJson('/api/scene-mode', { method: 'PUT', body });
  }

  /** `force` skips the server's recent-scan reuse (used when the user asks for a rescan). */
  scanCliRegistry(repoPath?: string, force?: boolean, signal?: AbortSignal, expected?: WorkspaceIdentity): Promise<CliRegistryScanResponse> {
    const expected_workspace = isWorkspaceIdentity(expected) ? { path: expected.path, generation: expected.generation } : undefined;
    const body = { repo_path: repoPath, force: force || undefined, expected_workspace };
    return this.readProviderNames('/api/cli-registry/scan', { method: 'POST', body }, signal);
  }

  installCli(request: CliInstallRequest): Promise<CliInstallResult> {
    // Only the driver or prerequisite id travels; the server runs its own allowlisted registry recipe.
    const body = 'prereq' in request ? { prereq: request.prereq, confirmed: true } : { id: request.cliId, confirmed: true };
    return this.requestJson('/api/cli-registry/install', { method: 'POST', body });
  }

  loginCli(cliId: string): Promise<CliLoginResult> {
    return this.requestJson('/api/cli-registry/login', { method: 'POST', body: { id: cliId } });
  }

  getWorkspaceInfo(signal?: AbortSignal): Promise<WorkspaceInfo> {
    return this.requestJson('/api/workspace/info', undefined, signal);
  }

  getLaunchBase(): Promise<LaunchBase> {
    return this.requestJson('/api/workspace/launch-base');
  }

  selectWorkspace(path: string): Promise<WorkspaceInfo> {
    return this.requestJson('/api/workspace/select', { method: 'POST', body: { path } });
  }

  browseWorkspace(): Promise<BrowseWorkspaceResult> {
    return this.requestJson('/api/workspace/browse', { method: 'POST', body: {} });
  }

  openWorkspacePath(options: { path?: string; reveal?: boolean } = {}): Promise<{ ok: boolean; path: string; reveal: boolean }> {
    if (this.mode === 'demo') {
      return Promise.resolve({ ok: true, path: options.path ?? '.', reveal: Boolean(options.reveal) });
    }
    return this.requestJson('/api/workspace/open', { method: 'POST', body: options });
  }

  createWorkspace(path: string, expected_workspace: WorkspaceIdentity): Promise<WorkspaceInfo & WorkspaceIdentity> {
    return this.requestJson('/api/workspace/create', { method: 'POST', body: { path, expected_workspace } });
  }

  setUnattendedConfig(settings: UnattendedSettings, expected_workspace: WorkspaceIdentity): Promise<UnattendedSettings> {
    return this.requestJson('/api/config/unattended', { method: 'PUT', body: { ...settings, expected_workspace } });
  }

  previewUnattended(body: UnattendedPreviewRequest, signal?: AbortSignal): Promise<UnattendedPreview> {
    return this.requestJson('/api/unattended/preview', { method: 'POST', body }, signal);
  }

  updatePhaseLimits(runId: string, limits: Partial<PhaseLimits>, workspace: WorkspaceIdentity): Promise<PhaseBudget> {
    return this.withRunWorkspace(workspace).writeRun(runId, 'PATCH', 'phase-limits', { limits });
  }

  markOutlier(runId: string, workspace: WorkspaceIdentity): Promise<OutlierResult> {
    return this.withRunWorkspace(workspace).writeRun(runId, 'POST', 'outlier', {});
  }

  initGitWorkspace(expectedWorkspace?: WorkspaceIdentity): Promise<InitGitResult> {
    const body = expectedWorkspace ? { expected_workspace: expectedWorkspace } : {};
    return this.requestJson('/api/workspace/init-git', { method: 'POST', body });
  }

  getWorktreePresets(): Promise<WorktreePresetsResponse> {
    if (this.mode === 'demo') {
      return Promise.resolve({
        workspace: { path: '/demo/repo', generation: 1 },
        config_path: '/demo/repo/.baton/baton.toml',
        explicit: false,
        shared_dirs: [],
        copy_files: [],
        effective_shared_dirs: [],
        candidates: { shared_dirs: [], copy_files: [] },
        missing_shared_dirs: [],
        missing_copy_files: [],
        editable_venv_warnings: [],
      });
    }
    return this.requestJson('/api/workspace/worktree-presets');
  }

  updateWorktreePresets(
    input: UpdateWorktreePresetsInput,
    expectedWorkspace?: WorkspaceIdentity,
  ): Promise<WorktreePresetsResponse> {
    if (this.mode === 'demo') {
      return Promise.resolve({
        workspace: expectedWorkspace ?? { path: '/demo/repo', generation: 1 },
        config_path: '/demo/repo/.baton/baton.toml',
        explicit: true,
        shared_dirs: [...input.shared_dirs],
        copy_files: [...input.copy_files],
        effective_shared_dirs: [...input.shared_dirs],
        candidates: { shared_dirs: [], copy_files: [] },
        missing_shared_dirs: [],
        missing_copy_files: [],
        editable_venv_warnings: [],
      });
    }
    return this.requestJson('/api/workspace/worktree-presets', {
      method: 'PUT',
      body: {
        shared_dirs: input.shared_dirs,
        copy_files: input.copy_files,
        ...(expectedWorkspace ? { expected_workspace: expectedWorkspace } : {}),
      },
    });
  }

  getLineupProfiles(signal?: AbortSignal): Promise<LineupProfilesResponse> {
    if (this.mode === 'demo') return Promise.resolve({ profiles: [], last_used: null });
    return this.requestJson('/api/lineup-profiles', undefined, signal);
  }

  saveLineupProfile(payload: {
    id?: string;
    updated_at?: number;
    name: string;
    roles: Record<string, string>;
    model_overrides?: Record<string, string>;
    panelists?: PanelSpecialist[];
    /** Refuse with LINEUP_NAME_TAKEN instead of replacing a lineup of the same name. */
    create_only?: boolean;
  }): Promise<SaveLineupProfileResponse> {
    if (this.mode === 'demo') {
      const profile: SavedLineupProfile = {
        id: payload.id ?? 'demo-profile',
        name: payload.name,
        roles: payload.roles,
        model_overrides: payload.model_overrides ?? {},
        ...(payload.panelists?.length ? { panelists: payload.panelists } : {}),
        updated_at: Date.now() / 1000,
      };
      return Promise.resolve({ profile, profiles: [profile], last_used: null });
    }
    return this.requestJson('/api/lineup-profiles', { method: 'POST', body: payload });
  }

  deleteLineupProfile(profileId: string, updatedAt?: number): Promise<LineupProfilesResponse> {
    if (this.mode === 'demo') return Promise.resolve({ profiles: [], last_used: null });
    const version = updatedAt === undefined ? '' : '?updated_at=' + encodeURIComponent(updatedAt);
    return this.requestJson(`/api/lineup-profiles/${encodeURIComponent(profileId)}${version}`, { method: 'DELETE' });
  }

  saveLastUsedLineup(payload: {
    /** When editing a remembered selection, reject a write that would replace a newer one. */
    updated_at?: number;
    roles: Record<string, string>;
    model_overrides?: Record<string, string>;
    profile_id?: string | null;
    profile_name?: string | null;
    panelists?: PanelSpecialist[];
    panel_auto_team?: boolean;
  }): Promise<LineupProfilesResponse> {
    if (this.mode === 'demo') return Promise.resolve({ profiles: [], last_used: null });
    return this.requestJson('/api/lineup-profiles/last-used', { method: 'POST', body: { ...payload, expected_workspace: this.runWorkspace } });
  }

  brainstormChat(payload: BrainstormChatRequest): Promise<BrainstormTurnResult> {
    return this.requestJson('/api/brainstorm/chat', { method: 'POST', body: payload });
  }

  async getGuidedSession(signal?: AbortSignal): Promise<GuidedSessionSnapshot> {
    const { session, workspace } = await this.requestJson<{ session: GuidedSession; workspace?: WorkspaceIdentity }>(
      '/api/guided/session', undefined, signal,
    );
    return workspace ? { ...session, workspace } : session;
  }

  async saveGuidedSession(
    session: GuidedSessionPatch,
    expectedWorkspace?: WorkspaceIdentity,
    expectedRevision?: number,
  ): Promise<GuidedSession> {
    const body: Record<string, unknown> = { session, expected_workspace: expectedWorkspace };
    if (expectedRevision !== undefined) body.expected_revision = expectedRevision;
    const response = await this.requestJson<{ session: GuidedSession }>('/api/guided/session', {
      method: 'PUT', body,
    });
    return response.session;
  }

  async resetGuidedSession(expectedWorkspace?: WorkspaceIdentity, visible?: GuidedSession): Promise<GuidedSession> {
    const path = '/api/guided/session/reset' + (visible ? '/brainstorm' : '');
    const { session } = await this.requestJson<{ session: GuidedSession }>(path, {
      method: 'POST', body: { expected_workspace: expectedWorkspace, active_run_id: visible?.active_run_id, brainstorm: visible?.brainstorm },
    });
    return session;
  }

  getL0Models(signal?: AbortSignal): Promise<L0ModelsResult> {
    return this.requestJson('/api/guided/l0-models', undefined, signal);
  }

  /** `keepTeam`: the page shows a team for this blueprint already, which stays while Settings and its tools are the same. */
  recommendBlueprint(rfcMarkdown: string, size?: ProjectSize | null, keepTeam?: boolean): Promise<GuidedRecommendResult> {
    return this.requestJson('/api/guided/recommend', {
      method: 'POST', body: { rfc_markdown: rfcMarkdown, size, keep_team: keepTeam, expected_workspace: this.runWorkspace },
    });
  }

  async proposeBindings(rfcMarkdown: string, signal?: AbortSignal): Promise<ProposeBindingsResponse> {
    if (this.mode === 'demo') {
      return { criteria: [], commands: [], bindings: [], status: 'unavailable', model: null, error: null };
    }
    return this.requestJson('/api/guided/propose-bindings', {
      method: 'POST', body: { rfc_markdown: rfcMarkdown, expected_workspace: this.runWorkspace },
    }, signal);
  }

  async getDismissedAttention(): Promise<string[]> {
    if (this.mode === 'demo') return [];
    const { fingerprints } = await this.requestJson<{ fingerprints: string[] }>('/api/attention/dismissed');
    return fingerprints;
  }

  async dismissAttention(fingerprint: string): Promise<string[]> {
    if (this.mode === 'demo') return [fingerprint];
    const { fingerprints } = await this.requestJson<{ fingerprints: string[] }>('/api/attention/dismiss', {
      method: 'POST',
      body: { fingerprint },
    });
    return fingerprints;
  }

  getModelCatalog(signal?: AbortSignal): Promise<ModelCatalogResponse> {
    return this.readProviderNames('/api/models/catalog', undefined, signal);
  }

  refreshModelCatalogInBackground(): Promise<BackgroundRefreshResult> {
    return this.requestJson('/api/models/catalog/sync', { method: 'POST', body: { background: true } });
  }

  queryModelUpgrades({ lineup, panelists, scenes, expected_workspace }: UpgradeQuery): Promise<UpgradeReply> {
    // A launch may include presentation and workflow fields outside the query contract.
    const body: UpgradeQuery = {
      lineup: { roles: lineup.roles, model_overrides: lineup.model_overrides },
      panelists: panelists?.map(({ id, provider, model }) => ({ id, provider, model })),
      scenes,
      ...(expected_workspace ? { expected_workspace } : {}),
    };
    return this.requestJson('/api/models/upgrades', { method: 'POST', body });
  }

  dismissModelUpgrades(body: Selection): Promise<{ ok: true }> {
    return this.requestJson('/api/models/upgrades/dismiss', { method: 'POST', body });
  }

  applyRoleModelUpgrades(body: ProjectSelection | SlotSelection): Promise<ProjectResult> {
    return this.requestJson('/api/config/role-models', { method: 'POST', body });
  }

  async syncModelCatalog(force = false): Promise<ModelCatalogSyncResponse> {
    const order = beginProviderNames();
    const res = await this.requestJson<ModelCatalogSyncResponse>('/api/models/catalog/sync', {
      method: 'POST',
      body: { force },
    });
    registerProviderDisplayNames(res.provider_display_names ?? res.catalog?.provider_display_names, order);
    return res;
  }

  getRunTaskDetail(runId: string, taskId: string, locale?: 'en' | 'zh'): Promise<RunTaskDetail> {
    const query = locale === 'zh' ? '?lang=zh' : '';
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskId)}${query}`);
  }

  getRunHandoffs(runId: string): Promise<RunHandoffsResponse> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/handoffs`);
  }

  getRelayTimeline(runId: string): Promise<RelayTimelineResponse> {
    if (this.mode === 'demo') return Promise.resolve({ run_id: runId, calls: 0, range: null, lanes: [] });
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/relay-timeline`);
  }

  /** The server answers 404 for a key this run did not record. */
  getRunArtifact(runId: string, artifactKey: string): Promise<RunArtifactResponse> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(artifactKey)}`);
  }

  /** The server answers 404 for a key no `gate_started` event of this run recorded. */
  getRunGateLog(runId: string, logKey: string): Promise<GateLiveLog> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/gate-logs/${encodeURIComponent(logKey)}`);
  }

  /**
   * The live output of one running model call: the newest call of a task or milestone (`target`), or one
   * `role_invoked` event (`call`). The standalone demo has no calls.
   */
  getRunLiveOutput(
    runId: string, options: { target?: string; call?: number; offset: number; raw?: boolean },
  ): Promise<LiveOutputChunk> {
    if (this.mode === 'demo') {
      return Promise.resolve({
        call: null, running: false, available: false, offset: 0, text: '', eof: true, reset: false, capped: false,
      });
    }
    const query = new URLSearchParams();
    if (options.target !== undefined) query.set('target', options.target);
    if (options.call !== undefined) query.set('call', String(options.call));
    query.set('offset', String(options.offset));
    if (options.raw) query.set('raw', '1');
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/live-output?${query}`);
  }

  getRunEvidence(runId: string): Promise<RunEvidenceResponse> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/evidence`);
  }

  getRunRfc(runId: string): Promise<{ run_id: string; rfc: ArtifactText | null }> {
    if (this.mode === 'demo') return Promise.resolve({ run_id: runId, rfc: null });
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/rfc`);
  }

  /**
   * The run's code changes; with `file`, that one changed file in full. Unavailable diffs reject with
   * 409 `DIFF_UNAVAILABLE` and a `reason`; the standalone demo rejects the same way with reason `demo`.
   */
  getRunDiff(runId: string, file?: string): Promise<RunDiffResponse> {
    if (this.mode === 'demo') {
      return Promise.reject(new ApiError(409, 'Code changes are not available in the standalone demo',
        { code: 'DIFF_UNAVAILABLE', reason: 'demo' }));
    }
    const query = file === undefined ? '' : `?file=${encodeURIComponent(file)}`;
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/diff${query}`);
  }

  /** The models chosen by hand for the run's tasks and milestones; the standalone demo has none and allows no change. */
  previewLaunchReview(lineup: WorkflowLineup, policy: ReviewSeparationPolicy, subscriptionOnly: boolean, workspace: WorkspaceIdentity): Promise<ReviewSeparationPreview> {
    return this.requestJson('/api/runs/review-preview', {
      method: 'POST', body: { lineup, review_separation: policy, subscription_only: subscriptionOnly, expected_workspace: workspace },
    });
  }

  previewNodeModels(
    runId: string, changes: PutNodeModelRequest | NodeModelChanges, expectedWorkspace: WorkspaceIdentity | undefined = this.runWorkspace,
  ): Promise<ReviewSeparationPreview> {
    if (!expectedWorkspace) {
      return Promise.reject(new ApiError(400, 'Workspace identity is required for node model preview', { code: 'BAD_REQUEST' }));
    }
    return this.writeRun(runId, 'POST', 'node-models/preview', { changes, expected_workspace: expectedWorkspace });
  }

  putConfigReviewSeparation(policy: ReviewSeparationPolicy, expectedWorkspace = this.runWorkspace): Promise<{ review_separation: ReviewSeparationPolicy }> {
    return this.requestJson('/api/config/review-separation', {
      method: 'PUT', body: { review_separation: policy, expected_workspace: expectedWorkspace },
    });
  }

  getNodeModels(runId: string): Promise<NodeModelsResponse> {
    if (this.mode === 'demo') {
      return Promise.resolve({ run_id: runId, editable: false, tasks: [], milestones: [], options: { execute: [], review: [] } });
    }
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/node-models`);
  }

  /** Replaces one node's choice; refusals carry a `code`, such as 409 `NODE_NOT_EDITABLE` once a task has started. */
  putNodeModel(runId: string, body: PutNodeModelRequest): Promise<NodeModelsResponse> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/node-models`, { method: 'PUT', body });
  }

  /** Consultation record and bounded report texts, by run id only. */
  getRunPanelTrace(runId: string): Promise<RunPanelTraceResponse> {
    if (this.mode === 'demo') {
      return Promise.resolve({
        run_id: runId,
        has_panel: false,
        has_trace: false,
        trace: null,
        reports: {},
        master_spec: null,
      });
    }
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/panel-trace`, undefined, undefined, true);
  }

  confirmCriterionBinding(runId: string, body: Omit<CriterionBindingInput, 'source'>): Promise<ConfirmCriterionBindingResponse> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/criterion-bindings/confirm`, { method: 'POST', body });
  }

  /** `mode: 'plain'` asks for plain-language explanations instead; an empty string means none is needed. */
  translateRunTexts(runId: string, locale: 'zh' | 'en', texts: string[], mode?: 'plain'): Promise<RunTranslationsResponse> {
    return this.writeRun(runId, 'POST', 'translations', mode ? { locale, texts, mode } : { locale, texts });
  }

  resolveRunTask(runId: string, { taskId, choice, note = '' }: ResolveRunTaskRequest): Promise<ResolveRunTaskResult> {
    return this.writeRun(runId, 'POST', 'resolve', { task_id: taskId, choice, note });
  }

  finalizeRun(
    runId: string, { action, note = '', stash_dirty, background, reviewed_merge_sha, unattended }: FinalizeRequest,
  ): Promise<FinalizeResult | FinalizeAccepted> {
    return this.writeRun(runId, 'POST', 'finalize', {
      action, note, reviewed_merge_sha, unattended,
      ...(stash_dirty ? { stash_dirty: true } : {}), ...(background ? { background: true } : {}),
    });
  }

  /** The latest background approval of a run that still applies to its current result, or null. */
  getRunApproval(runId: string): Promise<RunApprovalResponse> {
    if (this.mode === 'demo') return Promise.resolve({ run_id: runId, approval: null });
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/approval`);
  }

  requestChanges(
    runId: string, note: string, criterionBindings?: CriterionBindingInput[], approvalPolicy?: ApprovalPolicyInput,
    unattended?: UnattendedConfirmation, lineup?: WorkflowLineup,
  ): Promise<RevisionResult> {
    return this.writeRun(runId, 'POST', 'request-changes', {
      note,
      ...(criterionBindings?.length ? { criterion_bindings: criterionBindings } : {}),
      approval_policy: approvalPolicy,
      unattended,
      lineup,
    });
  }

  async approveAndMerge(runId: string, note = ''): Promise<ApproveAndMergeResult> {
    try {
      const result = await this.finalizeRun(runId, { action: 'approve', note }) as ApprovalSuccessResult;
      return result.reintegrated
        ? { kind: 'reintegrated', result: result as ApprovalSuccessResult & { reintegrated: true; gates: GateCommandResult[] } }
        : { kind: 'merged', result: result as ApprovalSuccessResult & { reintegrated?: false } };
    } catch (error) {
      if (error instanceof ApiError && error.status === 409) {
        const data = error.data;
        if (error.code === 'INTEGRATION_CONFLICT' && Array.isArray(data?.conflicts)
          && data.conflicts.every((path: unknown) => typeof path === 'string') && typeof data.base_head === 'string') {
          return { kind: 'conflict', error, conflicts: data.conflicts as string[], base_head: data.base_head };
        }
        if (error.code === 'GATE_FAILED' && Array.isArray(data?.gates)) {
          return { kind: 'gate_failed', error, gates: data.gates as GateCommandResult[] };
        }
        if (error.code === 'DIRTY_WORKTREE' && Array.isArray(data?.dirty_files)) {
          const dirtyFiles = data.dirty_files.filter((path: unknown): path is string => typeof path === 'string');
          const dirtyEntries = Array.isArray(data?.dirty_entries)
            ? data.dirty_entries.filter((entry: unknown): entry is DirtyWorktreeEntry =>
              isRecord(entry) && typeof entry.path === 'string'
              && (entry.status === 'modified' || entry.status === 'untracked'))
            : dirtyFiles.map((path) => ({ path, status: 'modified' as const }));
          return { kind: 'dirty_worktree', error, dirty_files: dirtyFiles, dirty_entries: dirtyEntries };
        }
      }
      throw error;
    }
  }

  restoreWorkspaceStash(stashSha: string): Promise<RestoreStashResult> {
    if (this.mode === 'demo') return Promise.resolve({ ok: true, restored: true, stash_sha: stashSha });
    return this.requestJson('/api/workspace/stash/restore', {
      method: 'POST', body: { stash_sha: stashSha },
    });
  }

  rollbackRun(runId: string, mode: RollbackMode, note = ''): Promise<RollbackResult> {
    return this.writeRun(runId, 'POST', 'rollback', { mode, note });
  }

  stopAndReplan(runId: string, timeoutSec?: number): Promise<StopAndReplanResult> {
    return this.writeRun(runId, 'POST', 'stop-and-replan', timeoutSec === undefined ? {} : { timeout_sec: timeoutSec });
  }

  archiveRun(runId: string, reason?: string): Promise<ArchiveRunResult> {
    return this.writeRun(runId, 'POST', 'archive', reason === undefined ? {} : { reason });
  }

  unarchiveRun(runId: string): Promise<ArchiveRunResult> {
    return this.writeRun(runId, 'POST', 'unarchive', {});
  }

  streamUrl(): string {
    return `${this.baseUrl}${this.workspaceRequestPath('/api/runs/stream')}`;
  }

  cachedQuotas(): ProviderQuotaEntry[] {
    const raw = this.health?.quotas;
    if (!Array.isArray(raw)) return [];
    const parsed: ProviderQuotaEntry[] = [];
    for (const item of raw) {
      if (!isRecord(item) || typeof item.provider !== 'string') continue;
      parsed.push({
        provider: item.provider,
        cooldown_until: typeof item.cooldown_until === 'number' ? item.cooldown_until : 0,
        consecutive_429s: typeof item.consecutive_429s === 'number' ? item.consecutive_429s : 0,
        last_rate_limit_at: typeof item.last_rate_limit_at === 'number' ? item.last_rate_limit_at : null,
        updated_at: typeof item.updated_at === 'number' ? item.updated_at : null,
        reset_at: typeof item.reset_at === 'number' ? item.reset_at : null,
        quota_kind: typeof item.quota_kind === 'string' ? item.quota_kind : 'unknown',
        rate_limit_summary: typeof item.rate_limit_summary === 'string' ? item.rate_limit_summary : '',
      });
    }
    return parsed;
  }

  async refreshQuotas(signal?: AbortSignal): Promise<ProviderQuotaEntry[]> {
    if (this.mode === 'demo' || this.authRequired) return [];
    const epoch = ++this.healthEpoch;
    const probe = await this.probeHealthOutcome(signal ?? new AbortController().signal).catch(() => null);
    if (!probe || signal?.aborted || this.authRequired) return [];
    if (epoch <= this.appliedHealth) return probe.kind === 'ok' ? this.cachedQuotas() : [];
    this.appliedHealth = epoch;
    this.publishHealth(probe);
    if (this.authRequired) this.notify(this.authLostListeners);
    return this.cachedQuotas();
  }

  async getRemoteSession(): Promise<RemoteAuthSessionStatus> {
    if (this.mode === 'demo') {
      return { auth_required: false, authenticated: false, transport_allowed: true, is_remote: false, allow_remote_finalize: false };
    }
    return this.requestJson('/api/remote-auth/session');
  }

  async loginRemote(code: string, deviceLabel = ''): Promise<{ authenticated: boolean }> {
    return this.requestJson('/api/remote-auth/login', {
      method: 'POST',
      body: { code, device_label: deviceLabel },
    });
  }

  async desktopLogin(code: string, signal?: AbortSignal): Promise<RemoteAuthSessionInfo> {
    const { session } = await this.requestJson<{ session: RemoteAuthSessionInfo }>(DESKTOP_LOGIN_PATH, {
      method: 'POST',
      body: { code },
    }, signal);
    return session;
  }

  async logoutRemote(): Promise<void> {
    if (this.mode === 'demo') return;
    await this.requestJson('/api/remote-auth/logout', { method: 'POST', body: {} });
  }

  async getRemoteAccessConfig(): Promise<RemoteAccessConfigResponse> {
    return this.requestJson('/api/remote-auth/config');
  }

  async updateRemoteAccessConfig(patch: {
    enabled?: boolean;
    allow_plaintext_lan?: boolean;
    allow_remote_finalize?: boolean;
    allow_remote_launch?: boolean;
  }): Promise<RemoteAccessConfigResponse> {
    return this.requestJson('/api/remote-auth/config', { method: 'PUT', body: patch });
  }

  async createRemotePairing(baseUrl?: string): Promise<RemotePairingResult> {
    return this.requestJson('/api/remote-auth/pair', {
      method: 'POST',
      body: baseUrl ? { base_url: baseUrl } : {},
    });
  }

  async revokeRemoteSessions(sessionId?: string): Promise<RemoteAccessConfigResponse> {
    return this.requestJson('/api/remote-auth/revoke', {
      method: 'POST',
      body: sessionId ? { session_id: sessionId } : {},
    });
  }

  private writeRun<T>(runId: string, method: 'POST' | 'PATCH', action: string, body: object): Promise<T> {
    return this.requestJson(`/api/runs/${encodeURIComponent(runId)}/${action}`, { method, body });
  }

  private workspaceRequestPath(path: string): string {
    const scoped = path === '/api/runs' || path.startsWith('/api/runs/')
      || path.startsWith('/api/briefing?run_id=')
      || path === '/api/workspace/open' || path === '/api/workspace/stash/restore';
    if (!this.runWorkspace || !scoped) return path;
    const query = new URLSearchParams({ expected_workspace: JSON.stringify(this.runWorkspace) });
    return `${path}${path.includes('?') ? '&' : '?'}${query}`;
  }

  private async probeHealthOutcome(signal: AbortSignal): Promise<HealthProbe> {
    const response = await this.fetchImpl(`${this.baseUrl}/api/health`, { method: 'GET', signal });
    if (response.status !== 200 && response.status !== 401) return null;
    const body: unknown = await response.json();
    if (!isRecord(body)) return null;
    if (response.status === 200) return body.status === 'ok' ? { kind: 'ok', health: body } : null;
    return body.status === 'auth_required' || body.auth_required === true
      ? { kind: 'auth_required', transportAllowed: body.transport_allowed !== false } : null;
  }

  private async requestJson<T>(
    path: string,
    write?: { method: 'POST' | 'PUT' | 'PATCH' | 'DELETE'; body?: object; locale?: Locale },
    signal?: AbortSignal,
    plainGet = false,
  ): Promise<T> {
    // Desktop login runs before the health probe can establish local mode.
    if (this.mode === 'demo' && path !== DESKTOP_LOGIN_PATH) throw new ApiError(0, 'Not available in standalone demo');

    const init = write ? {
      method: write.method,
      ...(write.body !== undefined ? {
        headers: { 'Content-Type': 'application/json', ...(write.locale ? { 'X-Baton-Locale': write.locale } : {}) },
        body: JSON.stringify(write.body),
      } : {}),
      ...(signal ? { signal } : {}),
    } : plainGet && !signal ? undefined : { method: 'GET' as const, ...(signal ? { signal } : {}) };
    // Recovery POST binds its source in the strict JSON body. Other run writes use the query.
    const requestPath = write?.method === 'POST' && /^\/api\/runs\/[^/]+\/recovery$/.test(path) ? path : this.workspaceRequestPath(path);
    const response = await this.fetchImpl(`${this.baseUrl}${requestPath}`, requestPath === path ? init : { ...init, cache: 'no-store' });

    if (!response.ok) {
      const body: unknown = await response.json().catch(() => null);
      const message = isRecord(body) && typeof body.error === 'string'
        ? body.error
        : response.statusText || `HTTP ${response.status}`;
      const apiError = new ApiError(response.status, message, isRecord(body) ? body : undefined);
      const basePath = path.split('?')[0];
      const isAuthLost = (response.status === 401 && apiError.code === 'AUTH_REQUIRED')
        || (response.status === 403 && apiError.code === 'PLAINTEXT_LAN_DISABLED');
      const authPaths = ['/api/health', '/api/remote-auth/session', '/api/remote-auth/login', DESKTOP_LOGIN_PATH];
      if (isAuthLost && !authPaths.includes(basePath)) this.notify(this.authLostListeners);
      throw apiError;
    }
    try {
      return await response.json() as T;
    } catch {
      throw new ApiError(502, `Invalid JSON response from ${path}`);
    }
  }
}
