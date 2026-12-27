import { ActionDock } from '../ui/ActionDock';
import { Modal } from '../ui/Modal';
import { readinessReasonTexts } from './ReadinessCapsule';
import { formatQuotaPillText } from './QuotaStatus';
import { Term } from '../term/Term';
import { deviceReducesMotion } from '../../lib/motion';
import type { LaunchReadinessResult } from './launchReadiness';
import { type ReactNode, createContext, isValidElement, useContext, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import type {
  ApprovalPolicySummary, CriterionBindingInput, CrossReviewSnapshot, GuidedLaunchRunRequest, LaunchBase, LaunchNotReadyEntry, PanelSpecialist,
  ModelCatalogResponse, ProjectSize, RecommendedLineup, RoleFallbackWarning, SavedLineupProfile, UpgradeQuery, WorkflowLineup, WorkflowMode,
  BatonApiClient, ModelUpgrade, SceneModeResponse, SceneTable, UpgradePrice, UpgradeScope, UpgradeSlot, UpgradeSlotStatus, WorkflowRecommendation,
} from '../../api/client';
import { isWorkspaceIdentity, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import { useI18n } from '../../i18n';
import { MESSAGES, type GuidedM3Messages, type Locale } from '../../i18n/messages';
import {
  formatDshChannelLabel, formatProviderDisplay, groupProvidersForSelect, isDshProvider, translateRole,
} from '../../i18n/presets';
import { APPROVAL_GATES, APPROVAL_PRESETS, derivePreset, type ApprovalGate } from '../../policy/approvalPolicy';
import { CrossReviewLaunchContext, needsCrossReviewConfirmation } from '../inspector/launchWizard';
import { ApprovalPolicyPicker } from '../settings/ApprovalPolicyPicker';
import { hasBlockMarkdown, MarkdownInline, MarkdownView } from '../ui/MarkdownView';
import { ModelPicker, type ModelPickerOption } from '../ui/ModelPicker';
import { Switch } from '../ui/switch';
import { buildSnapshot, eligibility, plannedCalls } from './crossReview';
import { CrossReviewConfirmModal } from './CrossReviewConfirmModal';
import { useLaunchBudget, type LaunchBudgetSource } from './LaunchBudget';
import { cooldownProviderSet } from '../../lib/providerQuota';
import type { QuotaRowInput } from './QuotaStatus';
import { REPAIR_COPY, type RepairPreviewView } from './repairPreview';
import {
  applySavedLineup, assignRoleModelSpec, assignRoleProvider, coerceEffort,
  effortDisplayName, effortOptionsFor, effortSourceFor, FAST_SPEED, matchSavedProfile, modelsForProvider, offersFastSpeed, parseRoleSpec,
} from './GuidedSetupStep';
import { WorkflowSwitchPill } from './WorkflowSwitchPill';
import './GuidedLaunchBar.css';

type Catalog = Pick<ModelCatalogResponse, 'models' | 'tier_recommendations' | 'role_tiers' | 'efforts'>;
type RecommendationCopy = GuidedM3Messages['recommendation'];

const MAX_REASONS = 3;
const ARRANGEMENTS = ['small_eco', 'medium_relay', 'large_panel', 'large_relay', 'custom_lineup_kept'] as const;
type Arrangement = typeof ARRANGEMENTS[number];

function policySlotSubscriptionOnly(slot: ReactNode): boolean | undefined {
  return isValidElement<{ subscriptionOnly?: unknown }>(slot) && typeof slot.props.subscriptionOnly === 'boolean'
    ? slot.props.subscriptionOnly : undefined;
}

export interface TeamRow {
  role: string;
  roleLabel: string;
  tool: string;
  model: string;
  effort: string;
  authUnverified?: true;
}

function fill(template: string, values: Record<string, string>): string {
  return template.replace(/\{(\w+)\}/g, (match, key: string) => values[key] ?? match);
}

const PROMPT_LOGIN_COMMANDS = new Set(['dsh', 'gemini', 'agy']);

/** One remediation line for a blocked role, chosen by the server's reason code. */
export function notReadyHint(entry: LaunchNotReadyEntry, locale: Locale): string {
  const copy = MESSAGES[locale].guided.m3.launch.notReady;
  const role = translateRole(entry.role, locale);
  const tool = formatProviderDisplay(entry.provider);
  if (entry.reason === 'not_installed') return copy.notInstalled(tool, role);
  if (entry.reason === 'not_authenticated' && entry.login_cmd) {
    const command = entry.login_cmd;
    return PROMPT_LOGIN_COMMANDS.has(command.trim().split(/\s+/, 1)[0])
      ? copy.notAuthenticatedPrompt(tool, role, command)
      : copy.notAuthenticated(tool, role, command);
  }
  if (entry.reason === 'missing_key' && entry.api_key_env) return copy.missingKey(tool, role, entry.api_key_env);
  return copy.unknown(tool, role);
}

/** One non-blocking line for a role that starts on its ready fallback. */
export function fallbackWarningText(entry: RoleFallbackWarning, locale: Locale): string {
  return MESSAGES[locale].guided.m3.launch.fallbackOnly(
    translateRole(entry.role, locale),
    formatProviderDisplay(entry.provider),
    formatProviderDisplay(entry.fallback),
  );
}

/** The preflight refusal hints, one per role the server reported. */
export function LaunchNotReadyHints({ entries, locale }: {
  entries: readonly LaunchNotReadyEntry[]; locale: Locale;
}) {
  if (!entries.length) return null;
  return (
    <div className="guided-launch-bar__not-ready" role="alert">
      <p className="guided-launch-bar__not-ready-title">{MESSAGES[locale].guided.m3.launch.notReadyTitle}</p>
      {entries.map((entry) => (
        <p key={`${entry.role}|${entry.provider}|${entry.reason}`}>
          <MarkdownInline text={notReadyHint(entry, locale)} />
        </p>
      ))}
    </div>
  );
}

function sizeWord(size: ProjectSize | null, copy: RecommendationCopy): string {
  return size ? copy.sizeWords[size] : copy.sizeWords.medium;
}

/** One row per role with its tool, model, effort and any sign-in badge. */
export function teamRows(lineup: Pick<RecommendedLineup, 'roles' | 'model_overrides'>, catalog: Catalog,
  locale: Locale, defaultModel: string, unverifiedProviders?: ReadonlySet<string>): TeamRow[] {
  return Object.entries(lineup.roles).map(([role, provider]) => {
    const spec = parseRoleSpec(lineup.model_overrides?.[role] ?? '', provider);
    const entry = modelsForProvider(catalog.models, provider).find((model) => model.id === spec.model)
      ?? catalog.models.find((model) => model.id === spec.model);
    const effort = spec.effort
      ? effortDisplayName(spec.effort,
        effortOptionsFor(entry, provider, catalog.efforts).find((option) => option.id === spec.effort)?.label
          ?? catalog.efforts.find((option) => option.id === spec.effort)?.label ?? spec.effort, locale)
      : '';
    const speed = spec.speed === FAST_SPEED ? MESSAGES[locale].guided.setup.speedFast : spec.speed;
    return {
      role,
      roleLabel: translateRole(role, locale),
      tool: formatProviderDisplay(provider),
      model: spec.model ? entry?.label ?? spec.model : defaultModel,
      effort: effort && speed ? `${effort} · ${speed}` : effort,
      ...(unverifiedProviders?.has(provider) ? { authUnverified: true as const } : {}),
    };
  });
}

/** One row per panel specialist: the perspective (the shipped ones translated), tool, model and effort as display names. */
export function panelistRows(panelists: readonly PanelSpecialist[], catalog: Catalog, locale: Locale,
  copy: GuidedM3Messages, unverifiedProviders?: ReadonlySet<string>): TeamRow[] {
  return panelists.map((member) => ({
    ...teamRows({ roles: { [member.id]: member.provider }, model_overrides: { [member.id]: `${member.provider}:${member.model}` } },
      catalog, locale, copy.lineup.defaultModel, unverifiedProviders)[0],
    roleLabel: copy.recommendation.panelPerspectives[member.perspective] ?? member.perspective,
  }));
}

/** The cross-review synthesizer as display names: tool, catalog model label and effort. */
export function synthesizerLabel(snapshot: Pick<CrossReviewSnapshot, 'synthesizer'>, catalog: Catalog, locale: Locale,
  copy: GuidedM3Messages): string {
  const { provider, model } = snapshot.synthesizer;
  const spec = model.startsWith(`${provider}:`) ? model : `${provider}:${model}`;
  const [row] = teamRows({ roles: { synthesizer: provider }, model_overrides: { synthesizer: spec } },
    catalog, locale, copy.lineup.defaultModel);
  return [row.tool, row.model, row.effort].filter(Boolean).join(' · ');
}

/** Medium when the tool offers it, else the nearest level above it, else the nearest below (`panel.panel_effort`). */
export function panelEffort(allowed: readonly string[], order: readonly string[]): string {
  const known = allowed.filter((id) => order.includes(id)).sort((a, b) => order.indexOf(a) - order.indexOf(b));
  const middle = order.indexOf('medium');
  return known.find((id) => order.indexOf(id) >= middle) ?? known[known.length - 1] ?? '';
}

/**
 * One specialist moved to another tool, model or effort. A tool that does not offer the current model takes
 * its first one; an effort the new choice does not take is replaced by the panel's rule.
 */
export function assignPanelist(panelists: readonly PanelSpecialist[], id: string,
  change: { provider?: string; model?: string; effort?: string }, catalog: Catalog): PanelSpecialist[] {
  return panelists.map((member) => {
    if (member.id !== id) return member;
    const current = parseRoleSpec(`${member.provider}:${member.model}`, member.provider);
    const provider = change.provider ?? member.provider;
    const models = modelsForProvider(catalog.models, provider);
    const model = change.model ?? (
      change.provider !== undefined && !models.some((entry) => entry.id === current.model)
        ? models[0]?.id ?? ''
        : current.model
    );
    const allowed = effortOptionsFor(models.find((entry) => entry.id === model), provider, catalog.efforts).map((option) => option.id);
    const wanted = change.effort ?? current.effort;
    const effort = allowed.includes(wanted) ? wanted : panelEffort(allowed, catalog.efforts.map((option) => option.id));
    return { ...member, provider, model: effort ? `${model}@${effort}` : model };
  });
}

/** Every specialist on the same model (whatever the tool or effort): the server refuses such a panel. */
export function panelistsShareOneModel(panelists: readonly PanelSpecialist[]): boolean {
  return panelists.length > 1 && new Set(panelists.map((member) => member.model.split('@')[0])).size < 2;
}

/** Restore saved choices against the current plan's perspectives and the host's ready models. */
export function applySavedPanelists(saved: readonly PanelSpecialist[] | null | undefined,
  template: readonly PanelSpecialist[] | null | undefined, providers: readonly string[], catalog: Catalog): PanelSpecialist[] | null {
  if (!saved?.length || !template?.length || saved.length !== template.length) return null;
  const savedById = new Map(saved.map((member) => [member.id, member]));
  const result: PanelSpecialist[] = [];
  for (const member of template) {
    const choice = savedById.get(member.id);
    if (!choice || !providers.includes(choice.provider)) return null;
    const parsed = parseRoleSpec(`${choice.provider}:${choice.model}`, choice.provider);
    if (!modelsForProvider(catalog.models, choice.provider).some((model) => model.id === parsed.model)) return null;
    result.push(assignPanelist([member], member.id, {
      provider: choice.provider, model: parsed.model, effort: parsed.effort || undefined,
    }, catalog)[0]);
  }
  return panelistsShareOneModel(result) ? null : result;
}

/** The only roles a lean run calls: one reviews the milestone, one builds (`engine._lean_flow_plan`). */
const LEAN_FLOW_ROLES = ['milestone_reviewer', 'critical_executor'];

/** The lineup as shown for this run's flow: a lean run lists only the roles it calls. Nothing is removed from the request. */
export function shownLineup<T extends Pick<RecommendedLineup, 'roles' | 'model_overrides'>>(lineup: T, lean: boolean): T {
  if (!lean) return lineup;
  const roles = Object.fromEntries(Object.entries(lineup.roles).filter(([role]) => LEAN_FLOW_ROLES.includes(role)));
  // A team that names its roles differently is shown whole.
  return Object.keys(roles).length ? { ...lineup, roles } : lineup;
}

/** Adjacent roles on the same tool, model and effort share one row (a small team shows as two or three rows). */
export function mergeTeamRows(rows: readonly TeamRow[], separator: string): TeamRow[] {
  const merged: TeamRow[] = [];
  for (const row of rows) {
    const last = merged[merged.length - 1];
    if (last && last.tool === row.tool && last.model === row.model && last.effort === row.effort
      && last.authUnverified === row.authUnverified) {
      merged[merged.length - 1] = { ...last, role: `${last.role}+${row.role}`, roleLabel: `${last.roleLabel}${separator}${row.roleLabel}` };
    } else {
      merged.push({ ...row });
    }
  }
  return merged;
}

/** The one-sentence conclusion for the arrangement the backend chose. */
export function recommendationHeadline(recommendation: WorkflowRecommendation, copy: RecommendationCopy): string {
  if (!recommendation.lineup) return copy.headlines.no_lineup;
  const code = ARRANGEMENTS.find((item) => item === recommendation.reason_code)
    ?? (recommendation.mode === 'panel' ? 'large_panel' : 'medium_relay');
  return fill(copy.headlines[code as Arrangement], { size: sizeWord(recommendation.size, copy) });
}

/** Up to three plain reasons in backend order (size and its basis, the arrangement, then notes). */
export function recommendationReasons(recommendation: WorkflowRecommendation, copy: RecommendationCopy): string[] {
  const codes = recommendation.explanation_codes.length
    ? recommendation.explanation_codes
    : [recommendation.reason_code || recommendation.explanation_key.replace(/^workflow\./, '')];
  const values = {
    size: sizeWord(recommendation.size, copy),
    names: (recommendation.missing_panelists ?? []).map(formatProviderDisplay).join(', '),
  };
  const texts = codes.map((code) => {
    const template = copy.reasons[code as keyof RecommendationCopy['reasons']];
    return template ? fill(template, values) : null;
  }).filter((text): text is string => !!text);
  return [...new Set(texts.length ? texts : [copy.unknownReason])].slice(0, MAX_REASONS);
}

export type FlowReason = 'size_not_small' | 'panel_mode' | 'lean_flow_off' | 'no_verification_command';

export interface LaunchFlow {
  flow: 'lean' | 'full';
  /** Why the lean flow is not used; null for a lean run. */
  reason: FlowReason | null;
  /** This run may switch between the lean and the full flow. */
  switchable: boolean;
}

/** One plain sentence for the flow, and why the lean flow is not used. */
export interface FlowLine {
  text: string;
  reason: string | null;
}

interface FlowRequest {
  mode: WorkflowMode;
  lineup: Pick<WorkflowLineup, 'size'>;
  lean_flow?: boolean;
}

/**
 * The flow the engine picks for this request: the checks of `workflow_recommend.plan_flow`, in its order.
 * Null while no small recommendation has said whether the RFC has a check the gate can run as written.
 */
export function requestFlow(request: FlowRequest,
  recommendation: Pick<WorkflowRecommendation, 'size' | 'flow'> | null): LaunchFlow | null {
  if (request.lineup.size !== 'small') return { flow: 'full', reason: 'size_not_small', switchable: false };
  if (request.mode === 'panel') return { flow: 'full', reason: 'panel_mode', switchable: false };
  if (request.lean_flow === false) return { flow: 'full', reason: 'lean_flow_off', switchable: true };
  if (recommendation?.size !== 'small' || !recommendation.flow) return null;
  return recommendation.flow === 'lean'
    ? { flow: 'lean', reason: null, switchable: true }
    : { flow: 'full', reason: 'no_verification_command', switchable: false };
}

/** A revision keeps its parent's flow setting; an unknown flow says it is still being checked. */
export function flowLine(flow: LaunchFlow | 'inherited' | null, size: ProjectSize | null | undefined,
  copy: GuidedM3Messages): FlowLine {
  if (flow === 'inherited') return { text: copy.launch.flowInherited, reason: null };
  if (!flow) return { text: copy.launch.flowChecking, reason: null };
  if (flow.flow === 'lean') return { text: copy.launch.flowLean, reason: null };
  return {
    text: size === 'small' ? copy.launch.flowFullSmall : copy.launch.flowFull,
    reason: flow.reason ? copy.launch.flowWhy[flow.reason] : null,
  };
}

/** The RFC title: its first line when that is a `# ` heading. */
export function rfcTitle(markdown: string): string | null {
  const first = markdown.split(/\r?\n/).find((line) => line.trim());
  const match = first ? /^#\s+(.+)$/.exec(first.trim()) : null;
  return match ? match[1].trim() : null;
}

/** Where the run starts: the base commit, the previous run's result for a revision, or how reading it went. */
export type LaunchStart = LaunchBase | 'loading' | 'failed' | 'revision';

export interface LaunchConfirmation {
  title: string;
  start?: LaunchStart;
  team: TeamRow[];
  mode: string;
  flow: FlowLine;
  budget: string;
  limits?: string;
  missingSections: string | null;
  bindings?: LaunchBindings;
  error?: string | null;
}

export interface LaunchBindings {
  status: 'loading' | 'ready' | 'unavailable' | 'none';
  commands: readonly string[];
  rows: readonly {
    criterion_index: number;
    criterion_text: string;
    gate_commands: readonly string[];
    source: CriterionBindingInput['source'] | 'none';
  }[];
}

export type LaunchApprovalFields = Pick<GuidedLaunchRunRequest, 'approval_policy' | 'unattended'>;

export const LaunchApprovalContext = createContext<{
  budget?: LaunchBudgetSource;
  policy: ApprovalPolicySummary | null;
  inherited: boolean;
  saved: LaunchApprovalFields | null;
  prepare(fields: LaunchApprovalFields): void;
} | null>(null);

/** What the confirmation lists, rendered from the request the launch sends (or the saved pending one). */
function LaunchStartFact({ start, copy }: { start: LaunchStart; copy: GuidedM3Messages['launch'] }) {
  if (start === 'loading') return copy.startLoading;
  if (start === 'failed') return copy.startFailed;
  if (start === 'revision') return copy.startRevision;
  if (!start.sha) return <span role="alert">{fill(copy.startMissing, { branch: start.branch })}</span>;
  return (
    <>
      <code>{start.branch}@{start.sha.slice(0, 7)}</code>
      {start.current_branch && start.current_branch !== start.branch
        ? <p>{fill(copy.startOtherBranch, { branch: start.current_branch })}</p> : null}
      {start.uncommitted ? <p>{fill(copy.startUncommitted, { count: String(start.uncommitted) })}</p> : null}
    </>
  );
}

export function launchConfirmation(
  request: FlowRequest & { rfc_markdown: string; lineup: Pick<WorkflowLineup, 'roles' | 'model_overrides' | 'size'> },
  catalog: Catalog,
  recommendation: Pick<WorkflowRecommendation, 'size' | 'flow'> | null,
  context: { locale: Locale; copy: GuidedM3Messages; inherited: boolean; budget: string; limits?: string; missingSections: readonly string[];
    bindings?: LaunchBindings },
): LaunchConfirmation {
  const { locale, copy } = context;
  const separator = locale === 'zh' ? '、' : ', ';
  const flow = context.inherited ? 'inherited' : requestFlow(request, recommendation);
  const lean = flow !== 'inherited' && flow?.flow === 'lean';
  return {
    ...(context.bindings ? { bindings: context.bindings } : {}),
    title: rfcTitle(request.rfc_markdown) ?? copy.launch.untitled,
    team: mergeTeamRows(teamRows(shownLineup(request.lineup, lean), catalog, locale, copy.lineup.defaultModel), separator),
    mode: request.mode === 'panel' ? copy.launch.modePanel : copy.recommendation.overnight,
    flow: flowLine(flow, request.lineup.size, copy),
    budget: context.budget,
    ...(context.limits !== undefined ? { limits: context.limits } : {}),
    missingSections: context.missingSections.length
      ? fill(copy.launch.missingSections, { sections: context.missingSections.join(separator) }) : null,
  };
}

/** Whether the panel switch can be turned on, and the plain reason when it cannot. */
export function panelToggleState(panelFailure: string | null | undefined, locked: boolean):
  { disabled: boolean; reason: string | null } {
  return { disabled: locked || !!panelFailure, reason: panelFailure || null };
}

/** Commit together after project and custom scene writes succeed. Preserve customized. */
export type UpgradedSelection = Partial<Pick<import('./GuidedBrainstormStep').LaunchRequest, 'lineup' | 'panelists' | 'scenes'>>;

type UpgradeSelectionBase = Pick<import('./GuidedBrainstormStep').LaunchRequest, 'lineup' | 'panelists' | 'scenes'>;

export interface LaunchUpgradeContext {
  client: Pick<BatonApiClient, 'queryModelUpgrades' | 'refreshModelCatalogInBackground' | 'getModelCatalog'
    | 'applyRoleModelUpgrades' | 'updateSceneMode' | 'dismissModelUpgrades'> & LaunchBudgetSource['client'];
  request: import('./GuidedBrainstormStep').LaunchRequest;
  workspace: WorkspaceIdentity;
  sceneMode: Pick<SceneModeResponse, 'state' | 'customized' | 'table' | 'saved_table' | 'adjustments'> | (() => Promise<SceneModeResponse>);
}

export interface LaunchShellSlots {
  /** App 负责请求场景推荐并处理选择和隐藏，工作台只提供挂载位置。 */
  sceneOffer?: ReactNode;
  policySlot?: ReactNode;
}

export interface LaunchShellProps extends LaunchShellSlots {
  /** 工作台按当前阵容统一计算，胶囊与发车栏共享结果。 */
  launchResult?: LaunchReadinessResult;
  active?: boolean;
  /** 打开本页配置或通过 App 的设置深链进入渠道页。 */
  onOpenSetup?(): void;
  onOpenProviders?(): void;
}

export interface GuidedLaunchBarProps extends LaunchShellProps {
  lineupEditorRequested?: boolean;
  onLineupEditorOpened?(): void;
  upgradeSession?: import('./GuidedWorkbench').ModelUpgradeSession;
  upgradeContext?: LaunchUpgradeContext;
  budgetSource?: LaunchBudgetSource;
  onSceneModeUpdated?(sceneMode: SceneModeResponse): void;
  onCatalogUpdated?(catalog: ModelCatalogResponse): void;
  onUpgradesApplied?(selection: UpgradedSelection): void;
  recommendation: WorkflowRecommendation;
  lineup: RecommendedLineup;
  mode: WorkflowMode;
  previousSize: ProjectSize | null;
  showSwitch: boolean;
  /** A real panel preflight failure, if one was reported by the server. */
  panelFailure?: string | null;
  /** Roles the server refused because their primary provider is not ready. */
  notReady?: readonly LaunchNotReadyEntry[] | null;
  /** Provider ids whose tool is ready but whose sign-in could not be verified. */
  authUnverified?: readonly string[];
  /** The specialists the user chose for this run; absent while the recommended ones are used. */
  panelists?: readonly PanelSpecialist[] | null;
  /** Given while the specialists may be changed; null goes back to the recommended ones. */
  onPanelistsChange?(panelists: PanelSpecialist[] | null): void;
  /** Whether the next run defaults to auto-assembling specialists (true by default). */
  panelAutoTeam?: boolean;
  onPanelAutoTeamChange?(autoTeam: boolean): void;
  /** Last custom specialist lineup saved by the user, offered for one-click restore. */
  savedPanelists?: readonly PanelSpecialist[] | null;
  onRestoreSavedPanelists?(): void;
  providers: readonly string[];
  catalog: Catalog;
  profiles: readonly SavedLineupProfile[];
  pending: boolean;
  disabled: boolean;
  locked?: boolean;
  onLineupChange(lineup: RecommendedLineup): void;
  onModeChange(mode: WorkflowMode): void;
  onSwitch(): void;
  onDismissSwitch(): void;
  onLaunch(): void;
  primary?: boolean;
  /** This run's flow in plain words (`requestFlow`, then `flowLine`). */
  flow?: FlowLine;
  /** The switch back to the full flow, given only while this run may switch. */
  leanFlow?: { checked: boolean; onChange(checked: boolean): void } | null;
  /** This run uses the lean flow: the team table and editor list only the roles it calls. */
  leanTeam?: boolean;
  /** The switch to stop once the plan is ready; absent for a revision, which keeps its parent's choice. */
  pauseAfterPlan?: { checked: boolean; onChange(checked: boolean): void } | null;
  /** The parent owns the request snapshot displayed in the confirmation dialog. */
  confirmation?: LaunchConfirmation | null;
  onBindingRowChange?(criterionIndex: number, commands: string[], criterionText?: string): void;
  /** Merge these fields into a new start request before persisting it for retries. */
  onConfirm?(approval: LaunchApprovalFields): void;
  onCancelConfirm?(): void;
  /** The project policy for a fresh launch or the parent's baseline for a replan. Null means unavailable. */
  approvalPolicy?: ApprovalPolicySummary | null;
  /** True for a replan, which uses the parent baseline even in legacy interactive mode. */
  approvalPolicyInherited?: boolean;
  /** Pass the saved start request on retry, including when it has no explicit policy. */
  savedLaunch?: LaunchApprovalFields | null;
  /** Read-only project budget reported by the server. */
  budget?: string;
  /** Read-only project run limits reported by the server. */
  runLimits?: string;
  /** This project has no config of its own yet, so the default lineup is used. */
  configIsDefault?: boolean;
  onOpenBudget?(): void;
  sceneModeOn?: boolean;
  onOpenSceneSettings?: () => void;
  /** The repair path for this launch, from the read-only server preview; shown inside the confirmation. */
  repairPreview?: RepairPreviewView | null;
  /** Provider quota rows used only to label cooling channels in the model pickers. */
  quotas?: readonly QuotaRowInput[] | null;
  nowSec?: number;
  /** The project/run subscription-only lock, when the parent knows it. */
  subscriptionOnly?: boolean;
}

type UpgradeCopy = GuidedM3Messages['launch']['upgrades'];
type UpgradeErrorKey = 'queryFailed' | 'dismissFailed' | 'projectFailed' | 'projectSkipped' | 'sceneFailed' | 'conflict';
type SlotScope = UpgradeScope;
type UpgradeSlotState = { status: UpgradeSlotStatus; error?: string; stage?: 'apply' | 'scene' };
type UpgradeSlotStateMap = Record<string, UpgradeSlotState>;
interface UpgradeReplaceSelection { slots: UpgradeSlot[]; persistent: UpgradeSlot[]; legacy: boolean }
interface UpgradeRunOutcome { ok: boolean; results?: UpgradeSlotStateMap; changed?: string[]; error?: UpgradeErrorKey; conflict?: boolean }
const SCOPE_LABEL: Record<SlotScope, keyof UpgradeCopy> = { run_only: 'scopeRunOnly', project_role: 'scopeProjectRole', project_fallback: 'scopeProjectFallback', device_scene: 'scopeDeviceScene' };
const STATUS_LABEL: Record<UpgradeSlotStatus, keyof UpgradeCopy> = { applied: 'statusApplied', pending: 'statusPending', failed: 'statusFailed' };
const slotScope = (slot: UpgradeSlot): SlotScope => slot.scope
  ?? (slot.kind === 'fallback' ? 'project_fallback' : slot.kind === 'scene' ? 'device_scene' : 'run_only');
const isPersistentScope = (scope: SlotScope | undefined): scope is Exclude<SlotScope, 'run_only'> =>
  scope !== undefined && scope !== 'run_only';
const isConflictError = (error: unknown): boolean =>
  typeof error === 'object' && error !== null && (error as { status?: unknown }).status === 409;
const errorText = (error: unknown): string => error instanceof Error && error.message ? error.message : String(error);

function priceText({ price_from: before, price_to: after }: ModelUpgrade, copy: UpgradeCopy, separator: string, arrow: string) {
  if (!before || !after) return copy.noPrice;
  const rates = (price: UpgradePrice) =>
    [price.input_per_1m, price.output_per_1m, price.cached_input_per_1m].join(' / ');
  return rates(before) === rates(after) ? copy.samePrice : copy.rates + separator + rates(before) + arrow + rates(after);
}

function upgradedSelection(
  current: UpgradeSelectionBase,
  slots: readonly UpgradeSlot[],
  baseline: UpgradeSelectionBase = current,
  savedSceneTable?: SceneTable,
  allowScenes = true,
): UpgradedSelection {
  const next: UpgradedSelection = {};
  const roleSlots = slots.filter(slot => slot.kind === 'role' && (slot.scope ?? 'run_only') === 'run_only');
  if (roleSlots.length) {
    const nextOverrides = { ...current.lineup.model_overrides };
    let lineupChanged = false;
    for (const slot of roleSlots) {
      if (current.lineup.roles[slot.id] === baseline.lineup.roles[slot.id]
        && current.lineup.model_overrides[slot.id] === baseline.lineup.model_overrides[slot.id]) {
        nextOverrides[slot.id] = slot.to_spec;
        lineupChanged = true;
      }
    }
    if (lineupChanged) next.lineup = { ...current.lineup, model_overrides: nextOverrides };
  }
  const panelistSlots = slots.filter(slot => slot.kind === 'panelist');
  if (panelistSlots.length && current.panelists) {
    let panelistsChanged = false;
    const updatedPanelists = current.panelists.map(member => {
      const slot = panelistSlots.find(s => s.id === member.id);
      if (!slot) return member;
      const prior = baseline.panelists?.find(p => p.id === member.id);
      if (member.model === slot.from_spec && (!prior || (member.provider === prior.provider && member.model === prior.model))) {
        panelistsChanged = true;
        return { ...member, model: slot.to_spec };
      }
      return member;
    });
    if (panelistsChanged) next.panelists = updatedPanelists;
  }
  const sceneSlots = slots.filter(slot => slot.kind === 'scene');
  if (allowScenes && sceneSlots.length && current.scenes) {
    if (savedSceneTable) {
      next.scenes = savedSceneTable;
    } else {
      const cloned = structuredClone(current.scenes);
      for (const slot of sceneSlots) {
        const [scene, lane, index] = slot.id.split(':');
        const row = cloned[scene as keyof SceneTable];
        if (!row || (lane !== 'review' && lane !== 'execute') || row[lane][Number(index)] !== slot.from_spec) {
          if (slot.scope === 'device_scene') continue;
          throw new Error('Scene slot changed');
        }
        row[lane][Number(index)] = slot.to_spec;
      }
      next.scenes = cloned;
    }
  }
  return next;
}

/** Apply only selected device-scene slots onto the saved scene table previewed by the server. */
function upgradedSceneSlotTable(current: Pick<SceneModeResponse, 'table' | 'saved_table' | 'adjustments'>,
  slots: readonly UpgradeSlot[]): SceneTable {
  const { table, saved_table: raw, adjustments } = current;
  if (!raw && adjustments.length) throw new Error('Original scene table unavailable');
  const original = structuredClone(raw ?? table);
  const touched = new Set<string>();
  for (const slot of slots) {
    if (slot.kind !== 'scene') continue;
    const [name, lane, index] = slot.id.split(':');
    const scene = name as keyof SceneTable;
    const position = Number(index);
    const list = lane === 'review' || lane === 'execute' ? original[scene]?.[lane] : undefined;
    if (!list || !Number.isInteger(position) || position < 0) throw new Error('Scene slot changed');
    const source = raw ? list[position] : table[scene]?.[lane as 'review' | 'execute'][position];
    if (source !== slot.to_spec) {
      if (source !== slot.from_spec) throw new Error('Scene slot changed');
      list[position] = slot.to_spec;
    }
    touched.add(`${name}:${lane}`);
  }
  for (const key of touched) {
    const [name, lane] = key.split(':') as [keyof SceneTable, 'review' | 'execute'];
    original[name][lane] = Array.from(new Set(original[name][lane]));
  }
  return original;
}

// Match against each normalized slot, then replace all matching source entries while preserving unselected positions.
function upgradedSavedTable(current: Pick<SceneModeResponse, 'table' | 'saved_table' | 'adjustments'>,
  selected: ModelUpgrade[]): SceneTable {
  const { table, saved_table: raw, adjustments } = current;
  if (!raw && adjustments.length) throw new Error('Original scene table unavailable');
  const original = raw ?? table;
  const result = structuredClone(original);
  const touched = new Set<string>();
  for (const slot of selected.flatMap(item => item.slots)) {
    if (slot.kind !== 'scene') continue;
    const [name, lane, index] = slot.id.split(':');
    const scene = name as keyof SceneTable;
    if ((lane !== 'review' && lane !== 'execute') || table[scene]?.[lane][Number(index)] !== slot.from_spec) {
      throw new Error('Scene slot changed');
    }
    const sources: number[] = [];
    original[scene][lane].forEach((spec, idx) => {
      const adjustment = adjustments.find(a => a.scene === scene && a.slot === lane && a.before === spec);
      if ((adjustment?.after ?? spec) === slot.from_spec) sources.push(idx);
    });
    if (!sources.length) throw new Error('Saved scene slot changed');
    for (const source of sources) result[scene][lane][source] = slot.to_spec;
    touched.add(`${name}:${lane}`);
  }
  for (const key of touched) {
    const [name, lane] = key.split(':') as [keyof SceneTable, 'review' | 'execute'];
    result[name][lane] = Array.from(new Set(result[name][lane]));
  }
  return result;
}

/** Share the query with the React key so late binding suggestions cannot interrupt a replacement. */
function upgradeQuery(
  { lineup: { roles, model_overrides }, panelists, scenes }: LaunchUpgradeContext['request'],
  workspace?: WorkspaceIdentity | null,
): UpgradeQuery {
  const expected = isWorkspaceIdentity(workspace) && workspace.path.length > 0 && workspace.generation >= 1
    ? workspace : null;
  return {
    lineup: { roles, model_overrides },
    ...(panelists && { panelists }),
    ...(scenes && { scenes }),
    ...(expected ? { expected_workspace: expected } : {}),
  };
}

function UpgradeNotice({ context, session, pending, applying, onReplace, refreshRequested, onCatalogUpdated, onTargets }: {
  onTargets(targets: ModelUpgrade[]): void; refreshRequested: React.RefObject<boolean>;
  context: LaunchUpgradeContext; session: NonNullable<GuidedLaunchBarProps['upgradeSession']>;
  pending: boolean; applying: boolean;
  onReplace(targets: ModelUpgrade[], selection: UpgradeReplaceSelection, previous: UpgradeSlotStateMap): Promise<UpgradeRunOutcome>;
  onCatalogUpdated?(catalog: ModelCatalogResponse): void;
}) {
  const { client, request, workspace } = context;
  const catalogUpdatedRef = useRef(onCatalogUpdated);
  catalogUpdatedRef.current = onCatalogUpdated;
  const targetsRef = useRef(onTargets);
  targetsRef.current = onTargets;
  const { messages, locale } = useI18n();
  const separator = locale === 'zh' ? ' · ' : ' | ';
  const arrow = locale === 'zh' ? ' → ' : ' -> ';
  const copy = messages.guided.m3.launch.upgrades;
  const [items, setItems] = useState<ModelUpgrade[]>([]);
  const [savedFallbacks, setSavedFallbacks] = useState<string[]>([]);
  const [hidden, setHidden] = useState<string[]>([]);
  const [chosen, setChosen] = useState<string[] | null>(null);
  const [checkedSlots, setCheckedSlots] = useState<string[]>([]);
  const [results, setResults] = useState<UpgradeSlotStateMap>({});
  const [queryFailed, setQueryFailed] = useState(false);
  const [error, setError] = useState<UpgradeErrorKey | null>(null);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const writing = useRef(false);
  const active = useRef(false);

  useLayoutEffect(() => {
    active.current = true;
    let closed = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let polling = false;
    const query = upgradeQuery(request, workspace);
    async function read(initial: boolean) {
      try {
        const result = await client.queryModelUpgrades(query);
        if (closed) return;
        setItems(result.upgrades);
        setQueryFailed(false);
        if (initial && result.refreshing) startPolling();
        else targetsRef.current(result.upgrades);
      } catch {
        if (!closed) setQueryFailed(true);
      }
    }
    async function poll() {
      try {
        const fresh = await client.getModelCatalog();
        if (closed) return;
        if (fresh.models.length) catalogUpdatedRef.current?.(fresh);
        if (fresh.cache.refreshing) timer = setTimeout(poll, 1000);
        else await read(false);
      } catch {
        if (!closed) setQueryFailed(true);
      }
    }
    function startPolling() {
      if (closed || polling) return;
      polling = true;
      timer = setTimeout(poll, 1000);
    }
    async function refresh() {
      if (refreshRequested.current) return false;
      refreshRequested.current = true;
      try {
        return (await client.refreshModelCatalogInBackground()).started;
      } catch {
        return false; // The cached catalog is still usable.
      }
    }
    // The query can reach the server before the background job starts.
    queueMicrotask(() => {
      if (closed) return;
      void Promise.all([refresh(), read(true)]).then(([started]) => {
        if (started) startPolling();
      });
    });
    return () => {
      closed = true;
      active.current = false;
      clearTimeout(timer);
    };
  }, [client, reload]); // The key tracks only the upgrade query, workspace and scene state.

  // A late catalog poll can still return slots written before a scene save failed.
  const visible = items
    .filter(item => !session.skipped.has(item.fingerprint) && !hidden.includes(item.fingerprint))
    .map(item => savedFallbacks.includes(item.fingerprint)
      ? { ...item, slots: item.slots.filter(slot => slot.kind !== 'fallback') }
      : item)
    .filter(item => item.slots.length > 0);
  const fingerprints = visible.map(item => item.fingerprint);
  const dismissalFailed = visible.some(item => session.failedDismissals?.has(item.fingerprint));
  const selected = visible.filter(item => chosen?.includes(item.fingerprint));
  const disabled = busy || applying || pending;
  const hasPersistent = visible.some(item => item.slots.some(slot => isPersistentScope(slot.scope) && slot.slot_id));

  function selectionFor(targets: ModelUpgrade[]): UpgradeReplaceSelection {
    const slots = targets.flatMap(item => item.slots);
    if (slots.length > 0 && slots.every(slot => slot.scope === undefined)) return { slots, persistent: [], legacy: true };
    const picked = (slot: UpgradeSlot) => slot.slot_id !== undefined && checkedSlots.includes(slot.slot_id);
    return {
      slots: slots.filter(slot => !isPersistentScope(slot.scope) || picked(slot)),
      persistent: slots.filter(slot => isPersistentScope(slot.scope) && slot.slot_id && picked(slot)),
      legacy: false,
    };
  }

  async function perform(action: 'dismiss' | 'replace', targets: ModelUpgrade[]) {
    if (!active.current || writing.current || disabled || !targets.length) return;
    writing.current = true;
    setBusy(true);
    setError(null);
    const ids = targets.map(item => item.fingerprint);
    try {
      if (action === 'dismiss') {
        await client.dismissModelUpgrades({ fingerprints: ids });
        session.onSkip(ids);
        if (active.current) { setHidden(previous => [...previous, ...ids]); setChosen(null); }
      } else {
        const selection = selectionFor(targets);
        if (!selection.legacy && !selection.slots.length) return;
        const outcome = await onReplace(targets, selection, results);
        if (!active.current) return;
        if (outcome.results) setResults(previous => ({ ...previous, ...outcome.results }));
        if (outcome.changed?.length) setSavedFallbacks(previous => [...new Set([...previous, ...outcome.changed!])]);
        if (outcome.ok) { setHidden(previous => [...new Set([...previous, ...ids])]); setChosen(null); setError(null); }
        else if (outcome.error) setError(outcome.error);
      }
    } catch {
      if (action === 'dismiss') session.onDismissFailed?.(ids);
      if (active.current) setError('dismissFailed');
    } finally {
      if (active.current) { writing.current = false; setBusy(false); }
    }
  }

  function refreshPreview() {
    setReload(value => value + 1); setError(null); setQueryFailed(false); setItems([]);
    setChosen(null); setCheckedSlots([]); setResults({}); setHidden([]); setSavedFallbacks([]);
  }

  if (!visible.length && !error && !queryFailed) return null;
  const toggleSlot = (slotId: string, checked: boolean) => {
    setCheckedSlots(previous => checked ? [...new Set([...previous, slotId])] : previous.filter(key => key !== slotId));
    setResults(({ [slotId]: _, ...rest }) => rest);
  };
  return (
    <section className="guided-launch-bar__bindings guided-launch-bar__upgrade" aria-label={copy.title}>
      {queryFailed && <p role="status" className="guided-launch-bar__upgrade-message">{copy.queryFailed}</p>}
      {error ? (
        <p role="alert" className="guided-launch-bar__upgrade-message">
          {copy[error]}
          {error === 'conflict' && !disabled ? (
            <button type="button" className="guided-launch-bar__link" onClick={refreshPreview}>{copy.refresh}</button>
          ) : null}
        </p>
      ) : dismissalFailed && !busy && <p role="alert" className="guided-launch-bar__upgrade-message">{copy.dismissFailed}</p>}
      {visible.length > 0 && <>
        <h4>{copy.title}</h4>
        {hasPersistent && <p className="guided-launch-bar__panel-help">{copy.saveHint}</p>}
        {visible.map(item => {
          const id = item.fingerprint;
          const effort = (spec: string) => spec.split('@')[1] || messages.projectDefaults.effortDefault;
          const changes = new Set(item.slots.filter(s => effort(s.from_spec) !== effort(s.to_spec))
            .map(s => effort(s.from_spec) + arrow + effort(s.to_spec)));
          const label = <span>{[
            item.from_label + arrow + item.to_label, formatProviderDisplay(item.provider),
            changes.size > 0 && `${copy.effort} ${[...changes].join(', ')}`,
            item.availability === 'feed' && copy.unverified, priceText(item, copy, separator, arrow),
          ].filter(Boolean).join(separator)}</span>;
          return <div key={id} className="guided-launch-bar__upgrade-row">
            {chosen ? <label>
              <input type="checkbox" value={id} checked={chosen.includes(id)} disabled={disabled}
                onChange={event => setChosen(event.currentTarget.checked ? [...chosen, id] : chosen.filter(key => key !== id))} />
              {label}
            </label> : <p>{label}</p>}
            <ul className="guided-launch-bar__upgrade-slots">
              {item.slots.map((slot, index) => {
                const scope = slot.scope ?? slotScope(slot);
                const slotId = slot.slot_id;
                const persistent = isPersistentScope(slot.scope) && Boolean(slotId);
                const state = slotId ? results[slotId] : undefined;
                const body = <>
                  <span className="guided-launch-bar__upgrade-scope">{copy[SCOPE_LABEL[scope]]}</span>
                  <code className="guided-launch-bar__upgrade-target">{slot.id}</code>
                  <span className="sr-only">{slot.scope ?? scope}</span>
                  <code>{slot.from_spec}</code><span>{arrow}</span><code>{slot.to_spec}</code>
                  {state ? <span className="guided-launch-bar__upgrade-status" data-upgrade-status={state.status}>
                    {copy[STATUS_LABEL[state.status]]}</span> : null}
                  {state?.status === 'failed' && state.error ? <span className="guided-launch-bar__upgrade-error">{state.error}</span> : null}
                </>;
                const attrs = { 'data-upgrade-scope': scope, 'data-upgrade-status': state?.status };
                return persistent && slotId ? <li key={`${slot.kind}:${slot.id}:${slotId}`} data-upgrade-slot={slotId} {...attrs}>
                  <label>
                    <input type="checkbox" value={slotId} checked={checkedSlots.includes(slotId)} disabled={disabled}
                      onChange={event => toggleSlot(slotId, event.currentTarget.checked)} />
                    {body}
                  </label>
                </li> : <li key={`${slot.kind}:${slot.id}:${slot.from_spec}:${index}`} {...attrs}>{body}</li>;
              })}
            </ul>
          </div>;
        })}
        <div className="guided-launch-bar__confirm-actions">
          <button type="button" className="guided-setup__button"
            disabled={disabled || (!selectionFor(visible).legacy && !selectionFor(visible).slots.length)}
            onClick={() => void perform('replace', visible)}>{copy.all}</button>
          <button type="button" className="guided-setup__button"
            disabled={disabled || !(chosen ? selected.length : visible.length)
              || (!selectionFor(chosen ? selected : visible).legacy && !selectionFor(chosen ? selected : visible).slots.length)}
            onClick={() => void perform('replace', chosen ? selected : visible)}>{copy.apply}</button>
          {chosen === null ? <button type="button" className="guided-setup__button" disabled={disabled}
            onClick={() => setChosen([])}>{copy.choose}</button> : null}
          <button type="button" className="guided-setup__button" disabled={disabled}
            onClick={() => { session.onSkip(fingerprints); setHidden(previous => [...previous, ...fingerprints]); setError(null); }}>
            {copy.skip}
          </button>
          <button type="button" className="guided-setup__button" disabled={disabled}
            onClick={() => void perform('dismiss', visible)}>{copy.dismiss}</button>
        </div>
      </>}
    </section>
  );
}

/** The parent owns readiness, persisted launch choices and launch idempotency. */
/** The repair path on the confirmation card: the switch, each seat's reachable path and why it stops there. */
function RepairPreviewSection({ view, locale, disabled, scope }: {
  view: RepairPreviewView; locale: Locale; disabled: boolean; scope: React.ReactNode;
}) {
  const copy = REPAIR_COPY[locale];
  const labelId = useId();
  const helpId = useId();
  const status = view.status === 'loading' ? !view.rows.length && copy.loading
    : view.status === 'failed' ? view.allow ? copy.failed : copy.failedOff
      : view.status === 'saved' ? copy.saved : null;
  return (
    <section className="guided-launch-bar__bindings guided-launch-bar__repair" aria-label={copy.title}
      data-repair-status={view.status}>
      <h4>{copy.title}</h4>
      <label className="guided-launch-bar__panel-switch">
        <input type="checkbox" role="switch" checked={view.allow} disabled={disabled || !view.onAllowChange}
          aria-labelledby={labelId} aria-describedby={helpId}
          onChange={(event) => view.onAllowChange?.(event.currentTarget.checked)} />
        <span id={labelId} className="guided-launch-bar__panel-title">{copy.switchLabel}</span>
        {scope}
      </label>
      <p id={helpId} className="guided-launch-bar__panel-help">{copy.help}</p>
      {view.changed ? <p role="alert" className="guided-launch-bar__confirm-warning">{copy.changed}</p> : null}
      {status ? <p role="status">{status}</p> : null}
      {view.status === 'failed' && view.onRetry ? (
        <button type="button" className="guided-launch-bar__link" disabled={disabled} onClick={view.onRetry}>{copy.retry}</button>
      ) : null}
      {view.rows.length ? (
        <table aria-label={copy.title}>
          <thead><tr>
            <th scope="col">{copy.seat}</th><th scope="col">{copy.start}</th><th scope="col">{copy.next}</th>
            <th scope="col">{copy.highest}</th><th scope="col">{copy.fixed}</th><th scope="col">{copy.fallbacks}</th>
            <th scope="col">{copy.limit}</th>
          </tr></thead>
          <tbody>
            {view.rows.map((row) => (
              <tr key={row.id} data-repair-seat={row.id}>
                <th scope="row">{row.seat}</th><td>{row.start}</td><td>{row.next}</td><td>{row.highest}</td>
                <td>{row.fixed ?? copy.none}</td><td>{row.fallbacks}</td><td>{row.limit ?? copy.none}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </section>
  );
}

/** The card and its cost check must use the same panel after a plan change or retry. */
export function useLaunchPanel(panelists?: readonly PanelSpecialist[] | null, recommendation?: WorkflowRecommendation | null) {
  const crossReview = useContext(CrossReviewLaunchContext);
  const selectedSpecialists = panelists ?? recommendation?.panelists ?? [];
  const crossReviewState = crossReview?.confirmation;
  const pendingSnapshot = crossReviewState?.status === 'off' || crossReviewState?.status === 'confirmed'
    ? crossReview?.pendingSnapshot : null;
  const plan = crossReview?.updatedPlan ?? pendingSnapshot ?? (crossReviewState?.enabled ? crossReviewState.snapshot : null);
  const seatSpecialists = (shown: CrossReviewSnapshot): PanelSpecialist[] => shown.seats.map(({ id, provider, model, effort }) => ({
    id, provider, model: effort ? `${model}@${effort}` : model,
    perspective: selectedSpecialists.find((seat) => seat.id === id)?.perspective ?? id,
  }));
  return { crossReview, crossReviewState, pendingSnapshot, plan, selectedSpecialists, seatSpecialists,
    specialists: plan ? seatSpecialists(plan) : selectedSpecialists,
    synthesizer: plan?.synthesizer ?? recommendation?.panel_synthesizer };
}

export function GuidedLaunchBar({
  upgradeContext: suppliedUpgradeContext, upgradeSession, onSceneModeUpdated, onCatalogUpdated, onUpgradesApplied, lineupEditorRequested, onLineupEditorOpened,
  recommendation, lineup, mode, previousSize, showSwitch, panelFailure, notReady, authUnverified = [],
  panelists, onPanelistsChange,
  panelAutoTeam = true, onPanelAutoTeamChange, savedPanelists, onRestoreSavedPanelists,
  providers, catalog, profiles, pending, disabled, locked = false, onLineupChange, onModeChange,
  onSwitch, onDismissSwitch, onLaunch, primary = true,
  flow, leanFlow, leanTeam = false, confirmation: confirmationView, onConfirm, onCancelConfirm, budget, runLimits,
  launchResult, active = true, sceneOffer, policySlot, configIsDefault, onOpenBudget, sceneModeOn, onOpenSceneSettings,
  onBindingRowChange, approvalPolicy: suppliedPolicy, approvalPolicyInherited: suppliedInheritance, savedLaunch: suppliedLaunch,
  pauseAfterPlan, repairPreview, budgetSource, quotas, nowSec, subscriptionOnly: suppliedSubscriptionOnly,
}: GuidedLaunchBarProps) {
  const { locale, messages } = useI18n();
  const copy = messages.guided.m3;
  const limitsCopy = messages.guided.limits;
  const policyCopy = messages.approvalPolicy;
  const setup = messages.guided.setup;
  const panelHint = useId();
  const panelHelp = useId();
  const pauseHelp = useId();
  const modelFieldId = useId();
  const crossReviewLabel = useId();
  const crossReviewHelp = useId();
  const crossReviewSwitch = useRef<HTMLButtonElement>(null);
  const { crossReview, crossReviewState, pendingSnapshot, plan, selectedSpecialists, specialists, seatSpecialists } =
    useLaunchPanel(panelists, recommendation);
  const approval = useContext(LaunchApprovalContext);
  const approvalPolicy = suppliedPolicy === undefined ? approval?.policy : suppliedPolicy;
  const approvalPolicyInherited = suppliedInheritance ?? approval?.inherited ?? false;
  const savedLaunch = suppliedLaunch === undefined ? approval?.saved : suppliedLaunch;
  const editor = useRef<HTMLDetailsElement>(null);
  useLayoutEffect(() => {
    if (!lineupEditorRequested || !editor.current) return;
    editor.current.open = true;
    onLineupEditorOpened?.();
  }, [lineupEditorRequested, onLineupEditorOpened]);
  const cardRef = useRef<HTMLElement>(null);
  const barMounted = useRef(true);
  const [applying, setApplying] = useState(false);
  const replacing = useRef(false);
  const replaceEpoch = useRef(0);
  useEffect(() => {
    barMounted.current = true;
    return () => {
      barMounted.current = false;
      replaceEpoch.current += 1;
    };
  }, []);
  const matchedProfile = matchSavedProfile(profiles, lineup,
    mode === 'panel' ? { selected: panelists, recommended: recommendation.panelists } : undefined);
  // Query and replace against the same seats shown after a server plan change.
  const upgradeContext = suppliedUpgradeContext && mode === 'panel' && specialists.length
    ? { ...suppliedUpgradeContext, request: { ...suppliedUpgradeContext.request, panelists: [...specialists] } }
    : suppliedUpgradeContext;
  const latestUpgradeContext = useRef(upgradeContext);
  latestUpgradeContext.current = upgradeContext;
  const upgradedModels = useRef(new Set<string>());
  const latestCatalog = useRef(catalog);
  latestCatalog.current = catalog;
  const catalogRead = useRef<Catalog | null>(null);
  const syncedCatalog = useRef<Catalog | null>(null);
  // Page-load discovery can finish before the card opens, adding or narrowing a successor's
  // capabilities. Sync the latest catalog once per catalog snapshot whenever role or panelist
  // upgrades are shown, without blocking normal launches.
  function syncMissingTargets(targets: ModelUpgrade[]) {
    if (!upgradeContext || !onCatalogUpdated || catalogRead.current === catalog || syncedCatalog.current === catalog) {
      return;
    }
    const hasLineupUpgrade = targets.some(({ slots }) =>
      slots.some(slot => slot.kind === 'role' || slot.kind === 'panelist'));
    if (!hasLineupUpgrade || typeof upgradeContext.client.getModelCatalog !== 'function') return;
    const { client } = upgradeContext;
    catalogRead.current = catalog;
    void client.getModelCatalog().then(fresh => {
      if (!barMounted.current || latestUpgradeContext.current?.client !== client || latestCatalog.current !== catalog) return;
      if (fresh.models.length) {
        syncedCatalog.current = fresh;
        onCatalogUpdated(fresh);
      } else {
        syncedCatalog.current = catalog;
      }
    }).catch(() => {}).finally(() => {
      if (catalogRead.current === catalog) catalogRead.current = null;
    });
  }
  const latestCallbacks = useRef({
    onUpgradesApplied, onSceneModeUpdated, dispatchCrossReview: crossReview?.dispatch,
    hasUpdatedPlan: Boolean(crossReview?.updatedPlan),
  });
  latestCallbacks.current = {
    onUpgradesApplied, onSceneModeUpdated, dispatchCrossReview: crossReview?.dispatch,
    hasUpdatedPlan: Boolean(crossReview?.updatedPlan),
  };
  const confirmationOpen = Boolean(!locked && !savedLaunch && confirmationView && upgradeContext && upgradeSession && onUpgradesApplied);
  const upgradeQueryKey = upgradeContext
    ? JSON.stringify([upgradeContext.workspace, upgradeQuery(upgradeContext.request), upgradeContext.sceneMode]) : '';
  const upgradeWorkspaceKey = upgradeContext ? JSON.stringify(upgradeContext.workspace ?? null) : '';
  useLayoutEffect(() => {
    if (!confirmationOpen) {
      replaceEpoch.current += 1;
      replacing.current = false;
      setApplying(false);
    }
    return () => {
      replaceEpoch.current += 1;
      replacing.current = false;
      setApplying(false);
    };
  }, [confirmationOpen, upgradeWorkspaceKey]);

  function applySelection(targets: ModelUpgrade[], next: UpgradedSelection, latestRequest: UpgradeSelectionBase) {
    if (next.lineup !== undefined && next.panelists === undefined && latestCallbacks.current.hasUpdatedPlan && latestRequest.panelists?.length) {
      next.panelists = latestRequest.panelists;
    }
    // The bar's selection effect dispatches lineupChanged when the owner installs the new specialists,
    // and explicit dispatch handles upgrades returning to the prior custom/recommended lineup after plan_changed.
    if (next.lineup !== undefined || next.panelists !== undefined || next.scenes !== undefined) {
      for (const target of targets) upgradedModels.current.add(`${target.provider}:${target.to_model}`);
      latestCallbacks.current.onUpgradesApplied?.(next);
      if (next.panelists !== undefined || next.lineup !== undefined) {
        latestCallbacks.current.dispatchCrossReview?.({ type: 'lineupChanged' });
      }
    }
  }

  async function runReplace(targets: ModelUpgrade[], selection: UpgradeReplaceSelection,
    previous: UpgradeSlotStateMap): Promise<UpgradeRunOutcome> {
    if (!confirmationOpen || !upgradeContext || !onUpgradesApplied || replacing.current || pending || !targets.length) {
      return { ok: false };
    }
    const epoch = replaceEpoch.current;
    const { client, request, workspace } = upgradeContext;
    const active = () => barMounted.current && epoch === replaceEpoch.current;
    replacing.current = true;
    setApplying(true);
    try {
      const results: UpgradeSlotStateMap = {};
      let changed: string[] = [];
      if (selection.legacy) {
        const project = targets.filter(item => item.slots.some(slot => slot.kind === 'fallback'));
        if (project.length) {
          try {
            const result = await client.applyRoleModelUpgrades({
              expected_workspace: workspace, fingerprints: project.map(item => item.fingerprint),
            });
            if (!active()) return { ok: false };
            if (result.skipped) return { ok: false, error: 'projectSkipped' };
            changed = result.changed ?? [];
          } catch (error) {
            return isConflictError(error)
              ? { ok: false, conflict: true, error: 'conflict', changed }
              : { ok: false, error: 'projectFailed', changed };
          }
        }
      } else {
        const toApply = selection.persistent.filter(slot => {
          const prior = previous[slot.slot_id!];
          return prior?.stage !== 'scene' && !(prior?.status === 'applied' && prior.stage === 'apply');
        });
        if (toApply.length > 0) {
          const ids = toApply.map(slot => slot.slot_id!);
          let appliedResult;
          try {
            appliedResult = await client.applyRoleModelUpgrades({ expected_workspace: workspace, selected_slot_ids: ids });
          } catch (error) {
            if (isConflictError(error)) return { ok: false, conflict: true, error: 'conflict' };
            const message = errorText(error);
            for (const slot of toApply) results[slot.slot_id!] = { status: 'failed', error: message, stage: 'apply' };
            return { ok: false, error: toApply.every(slot => slot.scope === 'device_scene') ? 'sceneFailed' : 'projectFailed', results };
          }
          if (!active()) return { ok: false };
          if (appliedResult.skipped) return { ok: false, error: 'projectSkipped' };
          changed = appliedResult.changed ?? [];
          const returned = appliedResult.results ?? [];
          for (const slot of toApply) {
            const slotId = slot.slot_id!;
            const found = returned.find(item => item.slot_id === slotId);
            results[slotId] = { status: found?.status ?? 'applied', ...(found?.error ? { error: found.error } : {}), stage: 'apply' };
          }
          const unfinished = toApply.filter(slot => results[slot.slot_id!].status !== 'applied');
          if (unfinished.length) {
            return { ok: false, error: unfinished.every(slot => slot.scope === 'device_scene') ? 'sceneFailed' : 'projectFailed', results };
          }
        }
      }

      const sceneSlots = selection.legacy ? [] : selection.persistent.filter(slot => slot.scope === 'device_scene');
      const sceneNeedsSync = selection.legacy
        ? targets.some(item => item.slots.some(slot => slot.kind === 'scene')) && latestUpgradeContext.current?.request.scenes !== undefined
        : sceneSlots.some(slot => previous[slot.slot_id!]?.stage !== 'scene' || previous[slot.slot_id!]?.status !== 'applied');
      let savedSceneTable: SceneTable | undefined;
      let allowScenes = true;
      if (sceneNeedsSync) {
        const liveContext = latestUpgradeContext.current;
        if (!liveContext) return { ok: false, results, changed };
        const source = liveContext.sceneMode;
        const fetched = typeof source === 'function' ? await source() : null;
        const current = fetched ?? (typeof source === 'function' ? await source() : source);
        if (!active()) return { ok: false };
        if ((fetched && fetched.state !== 'on') || liveContext.request.scenes === undefined) {
          allowScenes = false;
          if (fetched && fetched.state !== 'on') latestCallbacks.current.onSceneModeUpdated?.(fetched);
        }
        const failScene = (error?: string) => {
          if (!selection.legacy) for (const slot of sceneSlots) results[slot.slot_id!] = { status: 'failed', ...(error ? { error } : {}), stage: 'scene' };
          return { ok: false as const, error: 'sceneFailed' as const, results, changed };
        };
        if (!selection.legacy) {
          if (fetched) {
            latestCallbacks.current.onSceneModeUpdated?.(fetched);
            savedSceneTable = fetched.table;
          } else if (current.customized) {
            savedSceneTable = upgradedSceneSlotTable(current, sceneSlots);
          }
          for (const slot of sceneSlots) results[slot.slot_id!] = { status: 'applied', stage: 'scene' };
        } else if (current.customized && allowScenes) {
          if (current.state === 'unset') return failScene();
          let table: SceneTable;
          try {
            table = upgradedSavedTable(current, targets);
          } catch (error) {
            return failScene(errorText(error));
          }
          try {
            const saved = await client.updateSceneMode({ state: current.state, table, expected_workspace: workspace });
            const currentWorkspace = latestUpgradeContext.current?.workspace;
            // App retains the saved table for this workspace even if switching to mobile unmounted this blueprint.
            if (JSON.stringify(currentWorkspace ?? null) === JSON.stringify(workspace ?? null)) {
              latestCallbacks.current.onSceneModeUpdated?.(saved);
            }
            if (!active()) return { ok: false };
            savedSceneTable = saved.table;
          } catch (error) {
            if (isConflictError(error)) return { ok: false, conflict: true, error: 'conflict', results, changed };
            return failScene(errorText(error));
          }
        }
      }

      const latestRequest = latestUpgradeContext.current?.request;
      if (!latestRequest) return { ok: false, results, changed };
      const slots = selection.legacy ? targets.flatMap(item => item.slots) : selection.slots;
      applySelection(targets, upgradedSelection(latestRequest, slots, request, savedSceneTable, allowScenes), latestRequest);
      return { ok: true, results, changed };
    } catch (error) {
      return isConflictError(error) ? { ok: false, conflict: true, error: 'conflict' } : { ok: false, error: 'sceneFailed' };
    } finally {
      if (active()) {
        replacing.current = false;
        setApplying(false);
      }
    }
  }
  const controlsDisabled = pending || locked || applying;
  const panelBlocked = recommendation.mode === 'panel' && !!panelFailure;
  const [draftApprovalGates, setDraftApprovalGates] = useState<ApprovalGate[]>();
  // Match the start API's legacy interactive default. A replan inherits its parent's baseline.
  const legacyInteractive = mode === 'interactive' && !approvalPolicyInherited;
  const baselineGates = legacyInteractive ? APPROVAL_PRESETS.step_by_step : approvalPolicy?.gates;
  const approvalOverride = savedLaunch ? savedLaunch.approval_policy : draftApprovalGates;
  const phase = useLaunchBudget(confirmationView && !savedLaunch ? budgetSource ?? approval?.budget ?? upgradeContext : undefined,
    { size: upgradeContext?.request.lineup.size ?? recommendation.size, approval_policy: approvalOverride,
      pause_after_plan: pauseAfterPlan?.checked || undefined }, approvalPolicyInherited, pending || applying);
  const effectiveGates = phase.policy?.gates ?? (typeof approvalOverride === 'string'
    ? APPROVAL_PRESETS[approvalOverride] : approvalOverride ?? baselineGates);
  const effectivePreset = effectiveGates && derivePreset(effectiveGates);
  const canEditPolicy = approvalPolicy !== undefined || draftApprovalGates !== undefined;
  const showPolicyPicker = canEditPolicy && effectiveGates && !pending && !savedLaunch && !confirmationView;
  const reasons = recommendationReasons(recommendation, copy.recommendation);
  const shown = shownLineup(lineup, leanTeam);
  const unverifiedProviders = new Set(authUnverified);
  const rows = mergeTeamRows(teamRows(shown, catalog, locale, copy.lineup.defaultModel, unverifiedProviders),
    locale === 'zh' ? '、' : ', ');
  const loginUnverifiedBadge = <span className="guided-launch-bar__login-unverified">{setup.loginUnverified}</span>;
  const ownTeam = lineup.customized || lineup.remembered === false;
  const lineupBudget = ownTeam ? copy.launch.lineupCustomBudget : lineup.budget
    ? copy.launch.lineupByBudget(messages.budgetProfile.options[lineup.budget].label) : null;
  const panel = panelToggleState(panelFailure, controlsDisabled);
  const choices = [...new Set([...providers, ...Object.values(lineup.roles)])];
  const groupedChoices = groupProvidersForSelect(choices);
  const dispatchCrossReview = crossReview?.dispatch;
  const crossReviewCopy = messages.guided.crossReview;
  const snapshot = plan ?? (panelFailure ? null : buildSnapshot({ ...recommendation, panelists: [...selectedSpecialists] }, catalog.models));
  const modelEligibility = eligibility(specialists, catalog.models);
  const reason = crossReviewState?.status === 'ineligible' ? crossReviewState.reason
    : modelEligibility.reason ?? (!snapshot ? 'ineligible' : null);
  const awaitingCrossReview = mode === 'panel' && crossReview !== null && needsCrossReviewConfirmation(crossReview);
  const [collapsed, setCollapsed] = useState(false);
  const blocked = launchResult?.state === 'blocked' || launchResult?.state === 'cooldown';
  const busy = pending || applying;
  const launchDisabled = disabled || busy || awaitingCrossReview || blocked || launchResult?.state === 'checking';
  const label = pending ? copy.launch.launching : copy.launch.action;
  const status = launchResult && copy.readiness[launchResult.state];
  const quotaNowSec = nowSec ?? Math.floor(Date.now() / 1000);
  const dockReason = blocked && launchResult && (launchResult.items.length ? (
    <ul>{launchResult.items.map((item, index) => (
      <li key={index}>{item.code === 'cooldown' ? formatQuotaPillText(item.quota, locale, quotaNowSec)
        : item.code === 'launch_blocked' ? item.message
        : item.code === 'check_failed' ? copy.readiness.checkFailed
        : readinessReasonTexts({ state: 'blocked', reasons: [item] }, false, locale)}</li>
    ))}</ul>
  ) : status);
  const crossReviewConfirm = active && primary && mode === 'panel' && !controlsDisabled && crossReviewState?.status === 'confirming'
    ? crossReviewState : null;
  const confirmation = active && primary && !crossReviewConfirm ? confirmationView : null;
  const yieldPrimary = !active || !primary || !!crossReviewConfirm || !!confirmationView;
  function cancelConfirmation() {
    if (busy) return false;
    onCancelConfirm?.();
  }
  useEffect(() => {
    if (!active && confirmationView) onCancelConfirm?.();
  }, [active, confirmationView, onCancelConfirm]);
  // A changed team needs a fresh query, but only opening the card starts a background scan.
  const refreshRequested = useRef(false);
  useLayoutEffect(() => {
    if (!confirmationView) refreshRequested.current = false;
  }, [confirmationView]);
  const bindings = confirmation?.bindings;

  // Compare choices from Blueprint, independent of any updated plan displayed after a conflict.
  const selection = JSON.stringify([lineup, panelists != null, selectedSpecialists, recommendation.panel_synthesizer, panelFailure]);
  const lastSelection = useRef<{ mode: WorkflowMode; selection: string; locked: boolean }>(null);
  useLayoutEffect(() => {
    const previous = lastSelection.current;
    lastSelection.current = { mode, selection, locked };
    if (!previous) return;
    if (previous.mode !== mode) dispatchCrossReview?.({ type: 'modeChanged' });
    else if (!locked && !previous.locked && previous.selection !== selection) dispatchCrossReview?.({ type: 'lineupChanged' });
  }, [mode, selection, locked, dispatchCrossReview]);
  useLayoutEffect(() => () => dispatchCrossReview?.({ type: 'lineupChanged' }), [dispatchCrossReview]);

  // A specialist needs a named model, so only tools the catalog lists models for can be chosen.
  const panelChoices = [...new Set([...providers, ...specialists.map((member) => member.provider)])]
    .filter((choice) => modelsForProvider(catalog.models, choice).length > 0);
  const groupedPanelChoices = groupProvidersForSelect(panelChoices);
  const thisRunOnly = <span className="guided-launch-bar__scope">{copy.launch.thisRunOnly}</span>;
  // A replan or the legacy interactive default does not use the project policy, so it gets no project-default badge.
  const policyScope = approvalOverride !== undefined ? thisRunOnly
    : effectivePreset && !approvalPolicyInherited && !legacyInteractive
      ? <span className="guided-launch-bar__scope">{copy.launch.projectDefault}</span> : null;

  function changeApprovalPolicy(gates: ApprovalGate[]) {
    const matchesBaseline = baselineGates?.length === gates.length && gates.every((gate) => baselineGates.includes(gate));
    setDraftApprovalGates(matchesBaseline ? undefined : gates);
  }

  const pickerDisabledReason = (option: ModelPickerOption) =>
    providers.length === 0 || providers.includes(option.provider) ? null : messages.guided.m3.l0Model.toolNotReady;
  const cooldownSet = cooldownProviderSet(quotas, quotaNowSec);
  for (const item of launchResult?.items ?? []) {
    if (item.code === 'cooldown') cooldownSet.add(item.quota.provider);
  }
  const subscriptionLock = suppliedSubscriptionOnly ?? policySlotSubscriptionOnly(policySlot);
  const sortContext = {
    readyProviders: [...providers],
    cooldownProviders: cooldownSet,
    ...(subscriptionLock === undefined ? {} : { subscriptionOnly: subscriptionLock }),
  };

  function modelOptionsFor(provider: string, models: ReturnType<typeof modelsForProvider>,
    parsed: ReturnType<typeof parseRoleSpec>): ModelPickerOption[] {
    const options: ModelPickerOption[] = models.map(entry => ({
      id: entry.id, label: entry.label, provider, model: entry.id,
      effort: entry.id === parsed.model && parsed.effort ? parsed.effort : undefined,
      speed: entry.id === parsed.model && parsed.speed === FAST_SPEED ? FAST_SPEED : undefined,
      contextWindow: entry.provider_context_windows?.[provider] ?? entry.context_window,
      provider_context_windows: entry.provider_context_windows,
    }));
    return parsed.model && !models.some(entry => entry.id === parsed.model) ? [...options, {
      id: parsed.model, label: parsed.model, provider, model: parsed.model,
      effort: parsed.effort || undefined, speed: parsed.speed === FAST_SPEED ? FAST_SPEED : undefined,
    }] : options;
  }

  // The card appears once the blueprint is first ready; bring it into view.
  useEffect(() => {
    cardRef.current?.scrollIntoView?.({ behavior: deviceReducesMotion() ? 'auto' : 'smooth', block: 'nearest' });
  }, []);

  return (
    <section ref={cardRef} className="guided-launch-bar" aria-label={copy.launch.title}
      data-state={launchResult?.state} data-pending-count={launchResult?.pendingCount}>
      {active && !confirmationView ? sceneOffer : null}
      {!confirmationView && approval?.budget?.conflict && (
        <p role="alert">{messages.unattended.UNATTENDED_PREVIEW_CHANGED}</p>
      )}
      <div className="guided-launch-bar__recommendation" hidden={collapsed} inert={collapsed}>
        <span className="guided-launch-bar__eyebrow">{copy.recommendation.title}</span>
        <p className="guided-launch-bar__headline">{recommendationHeadline(recommendation, copy.recommendation)}</p>
        <ul className="guided-launch-bar__reasons">{reasons.map((reason) => <li key={reason}>{reason}</li>)}</ul>
      </div>

      {!confirmation && (
        <p><Term id="budget-profile">{copy.launch.confirmBudget}</Term>: {budget ?? copy.launch.budgetLoading} &middot; <span className="guided-launch-bar__scope">{copy.launch.projectDefault}</span>
          {onOpenBudget && runLimits === undefined && <button type="button" data-open-budget className="guided-launch-bar__link" onClick={onOpenBudget}>{copy.launch.changeBudget}</button>}
        </p>
      )}
      {!confirmation && runLimits !== undefined ? (
        <p data-run-limits>
          {limitsCopy.title}: {runLimits} &middot; <span className="guided-launch-bar__scope">{copy.launch.projectDefault}</span>
          {onOpenBudget ? (
            <button type="button" data-open-limits className="guided-launch-bar__link" onClick={onOpenBudget}>
              {copy.launch.changeBudget}
            </button>
          ) : null}
        </p>
      ) : null}

      {!confirmation && (
        <div className="guided-launch-bar__policy" data-approval-policy={effectivePreset}>
          <p className="guided-launch-bar__policy-summary" role="status">
            {effectivePreset ? (
              <><span>{copy.launch.approvalPolicy}{locale === 'zh' ? '：' : ': '}</span><strong>{policyCopy.presets[effectivePreset]}</strong></>
            ) : policyCopy.unavailable}
            {policyScope}
          </p>
          {showPolicyPicker && (
            <details className="guided-launch-bar__policy-details">
              <summary>{policyCopy.changeForLaunch}{thisRunOnly}</summary>
              <ApprovalPolicyPicker gates={effectiveGates} onChange={changeApprovalPolicy} scope="run" />
              {approvalOverride !== undefined && (
                <button type="button" className="guided-launch-bar__link" onClick={() => setDraftApprovalGates(undefined)}>
                  {approvalPolicyInherited || legacyInteractive ? policyCopy.useInheritedPolicy : policyCopy.useProjectDefault}
                </button>
              )}
            </details>
          )}
        </div>
      )}
      {pauseAfterPlan ? (
        <div className="guided-launch-bar__pause" data-pause-after-plan>
          <label className="guided-launch-bar__panel-switch">
            <input type="checkbox" role="switch" checked={pauseAfterPlan.checked} disabled={controlsDisabled}
              aria-describedby={pauseHelp} onChange={(event) => pauseAfterPlan.onChange(event.currentTarget.checked)} />
            <span className="guided-launch-bar__panel-title">{copy.launch.pauseAfterPlan}</span>
            {thisRunOnly}
          </label>
          <p id={pauseHelp} className="guided-launch-bar__panel-help">{copy.launch.pauseAfterPlanHint}</p>
        </div>
      ) : null}

      {flow ? (
        <div className="guided-launch-bar__flow">
          <p className="guided-launch-bar__flow-text">{flow.text}</p>
          {flow.reason ? <p className="guided-launch-bar__panel-help">{flow.reason}</p> : null}
          {leanFlow ? (
            <label className="guided-launch-bar__panel-switch">
              <input type="checkbox" role="switch" checked={leanFlow.checked} disabled={controlsDisabled}
                onChange={(event) => leanFlow.onChange(event.currentTarget.checked)} />
              <span className="guided-launch-bar__panel-title">{copy.launch.leanSwitch}</span>
              {thisRunOnly}
            </label>
          ) : null}
        </div>
      ) : null}

      {lineupBudget && (
        <p className="guided-launch-bar__lineup-budget" data-lineup-budget={ownTeam ? 'custom' : lineup.budget}>
          {lineupBudget}
        </p>
      )}
      {configIsDefault ? (
        <p>
          {copy.launch.defaultLineupNotice}{' '}
          {onOpenBudget ? (
            <a data-open-project-config className="guided-launch-bar__link" href="#/settings/workflow?group=roles">
              {copy.launch.defaultLineupOpenConfig}
            </a>
          ) : null}
        </p>
      ) : null}
      {rows.length ? (
        <div className="guided-launch-bar__team" role="table" aria-label={copy.lineup.title}>
          <div className="guided-launch-bar__team-row guided-launch-bar__team-row--head" role="row">
            <span role="columnheader">{copy.lineup.role}</span>
            <span role="columnheader">{copy.lineup.provider}</span>
            <span role="columnheader">{copy.lineup.model}</span>
            <span role="columnheader">{copy.lineup.effort}</span>
          </div>
          {rows.map((row) => (
            <div key={row.role} className="guided-launch-bar__team-row" role="row">
              <span role="cell" className="guided-launch-bar__team-role">{row.roleLabel}</span>
              <span role="cell" className="guided-launch-bar__team-tool">
                {row.tool}
                {row.authUnverified ? loginUnverifiedBadge : null}
              </span>
              <span role="cell" className="guided-launch-bar__team-model">{row.model}</span>
              <span role="cell" className="guided-launch-bar__team-effort">{row.effort || '—'}</span>
            </div>
          ))}
        </div>
      ) : null}
      {sceneModeOn ? (
        <p className="guided-launch-bar__drawer-note" data-scene-launch-note="true">
          {copy.lineup.sceneMode.launchLine}
          {onOpenSceneSettings ? (
            <>
              {' '}
              <button
                type="button"
                data-action="scene-adjust"
                className="guided-launch-bar__link"
                disabled={applying} onClick={onOpenSceneSettings}
              >
                {copy.lineup.sceneMode.launchAdjust}
              </button>
            </>
          ) : null}
        </p>
      ) : null}

      {showSwitch ? (
        <div hidden={collapsed} inert={collapsed}>
          <WorkflowSwitchPill currentSize={previousSize} recommendedSize={recommendation.size}
            recommendedMode={recommendation.mode} disabled={controlsDisabled || panelBlocked} unavailable={panelBlocked}
            onSwitch={onSwitch} onDismiss={onDismissSwitch} />
        </div>
      ) : null}

      <details ref={editor} className="guided-launch-bar__drawer">
        <summary>{copy.lineup.open}{thisRunOnly}</summary>
        <p className="guided-launch-bar__drawer-note">{copy.lineup.description}</p>
        {shown !== lineup ? <p className="guided-launch-bar__drawer-note">{copy.lineup.leanNote}</p> : null}
        {Object.entries(shown.roles).map(([role, provider]) => {
          const parsed = parseRoleSpec(lineup.model_overrides?.[role] ?? '', provider);
          const models = modelsForProvider(catalog.models, provider);
          const selectedModel = models.find((model) => model.id === parsed.model);
          const awaitingCatalog = !selectedModel && upgradedModels.current.has(`${provider}:${parsed.model}`);
          const efforts = awaitingCatalog ? [] : effortOptionsFor(selectedModel, provider, catalog.efforts);
          // A known model whose tool takes no effort shows a note instead of a picker.
          const noEffort = !!selectedModel && efforts.length === 0;
          const unverified = effortSourceFor(selectedModel, provider) === 'default';
          const showDshChannel = isDshProvider(provider) && groupedChoices.dshChannels.length > 0;
          return (
            <fieldset key={role} disabled={controlsDisabled} className="guided-launch-bar__role"
              aria-label={translateRole(role, locale)}>
              <span className="guided-launch-bar__role-name">{translateRole(role, locale)}</span>
              <label>{copy.lineup.provider}
                <select className="guided-setup__input" value={groupedChoices.selectedToolValue(provider)}
                  onChange={(event) => {
                    const nextProvider = groupedChoices.resolveToolSelection(event.currentTarget.value, provider);
                    onLineupChange(assignRoleProvider(lineup, role, nextProvider, catalog));
                  }}>
                  {groupedChoices.toolOptions.map((opt) => <option key={opt.value} value={opt.value}>{opt.label}</option>)}
                </select>
              </label>
              {showDshChannel ? (
                <label>{copy.lineup.channel}
                  <select className="guided-setup__input" value={provider}
                    onChange={(event) => onLineupChange(assignRoleProvider(lineup, role, event.currentTarget.value, catalog))}>
                    {groupedChoices.dshChannels.map((channel) => (
                      <option key={channel} value={channel}>{formatDshChannelLabel(channel, locale)}</option>
                    ))}
                  </select>
                </label>
              ) : null}
              <div className="guided-launch-bar__field">
                <label htmlFor={`${modelFieldId}-role-${role}`}>{copy.lineup.model}</label>
                <ModelPicker
                  id={`${modelFieldId}-role-${role}`}
                  className="guided-setup__input"
                  options={modelOptionsFor(provider, models, parsed)}
                  sortContext={sortContext}
                  value={parsed.model}
                  allowAuto
                  autoLabel={setup.modelGroupLatest}
                  allowCustom
                  ariaLabel={`${copy.lineup.model} ${translateRole(role, locale)}`}
                  disabled={controlsDisabled}
                  locale={locale}
                  getOptionDisabledReason={pickerDisabledReason}
                  onChange={(value) => {
                    if (value === parsed.model) return;
                    const next = models.find((model) => model.id === value);
                    const available = effortOptionsFor(next, provider, catalog.efforts);
                    const effort = coerceEffort(parsed.effort, available,
                      next?.provider_defaults?.[provider] ?? next?.default_effort ?? '');
                    const speed = offersFastSpeed(next, provider) ? parsed.speed : '';
                    onLineupChange(assignRoleModelSpec(lineup, role, provider, value, effort, speed));
                  }}
                />
              </div>
              {noEffort ? (
                <p className="guided-launch-bar__effort-none">{setup.effortUnsupported}</p>
              ) : (
                <label>
                  <span>
                    {copy.lineup.effort}
                    {unverified ? (
                      <span className="guided-launch-bar__unverified" title={setup.effortUnverifiedTitle}>
                        {setup.effortUnverified}
                      </span>
                    ) : null}
                  </span>
                  <select className="guided-setup__input" value={parsed.effort} disabled={!parsed.model || awaitingCatalog} onChange={(event) =>
                    onLineupChange(assignRoleModelSpec(lineup, role, provider, parsed.model, event.currentTarget.value,
                      parsed.speed))}>
                    <option value="">—</option>
                    {parsed.effort && !efforts.some((effort) => effort.id === parsed.effort)
                      ? <option value={parsed.effort}>{parsed.effort}</option> : null}
                    {efforts.map((effort) => <option key={effort.id} value={effort.id}>{effortDisplayName(effort.id, effort.label, locale)}</option>)}
                  </select>
                </label>
              )}
              {offersFastSpeed(selectedModel, provider) && parsed.effort ? (
                <label className="guided-launch-bar__speed" title={setup.speedFastHint}>
                  <span>{setup.speedFast}</span>
                  <Switch checked={parsed.speed === FAST_SPEED} aria-label={setup.speedFast}
                    onCheckedChange={(on) => onLineupChange(assignRoleModelSpec(lineup, role, provider, parsed.model,
                      parsed.effort, on ? FAST_SPEED : ''))} />
                </label>
              ) : null}
            </fieldset>
          );
        })}
        {profiles.length ? (
          <div className="guided-launch-bar__saved">
            <label>{setup.savedProfilesTitle}{thisRunOnly}
              <select className="guided-setup__input" disabled={controlsDisabled} value={matchedProfile?.id ?? ''} onChange={(event) => {
                const profile = profiles.find((item) => item.id === event.currentTarget.value);
                if (profile) {
                  onLineupChange(applySavedLineup(lineup, profile, choices, catalog));
                  const applied = applySavedPanelists(profile.panelists, recommendation.panelists, providers, catalog);
                  if (applied) onPanelistsChange?.(applied);
                }
              }}>
                <option value="">—</option>
                {profiles.map((profile) => <option key={profile.id} value={profile.id}>{profile.name}</option>)}
              </select>
            </label>
          </div>
        ) : null}
      </details>

      {notReady ? <LaunchNotReadyHints entries={notReady} locale={locale} /> : null}

      <div className="guided-launch-bar__footer">
        <div className="guided-launch-bar__panel">
          <label className="guided-launch-bar__panel-switch">
            <input type="checkbox" role="switch" checked={mode === 'panel'} disabled={panel.disabled}
              aria-describedby={panel.reason ? `${panelHelp} ${panelHint}` : panelHelp}
              onChange={(event) => onModeChange(event.currentTarget.checked ? 'panel' : 'overnight')} />
            <span className="guided-launch-bar__panel-title">{copy.recommendation.panel}</span>
            {thisRunOnly}
          </label>
          <p id={panelHelp} className="guided-launch-bar__panel-help"><Term id="specialist-panel">{copy.recommendation.panel}</Term>{locale === 'zh' ? '：' : ': '}{copy.recommendation.panelHelp}</p>
          {mode === 'panel' && onPanelAutoTeamChange ? (
            <div className="guided-launch-bar__panel-help">
              <label className="guided-launch-bar__panel-switch">
                <input type="checkbox" role="switch" checked={panelAutoTeam} disabled={controlsDisabled}
                  onChange={(event) => onPanelAutoTeamChange(event.currentTarget.checked)} />
                <span className="guided-launch-bar__panel-title">{copy.recommendation.panelAutoTeam}</span>
              </label>
              <p className="guided-launch-bar__panel-help">{copy.recommendation.panelAutoTeamHint}</p>
            </div>
          ) : null}
          {mode === 'panel' && specialists.length ? (
            <div className="guided-launch-bar__panel-help">
              {copy.recommendation.panelMembers}
              <ul className="guided-launch-bar__confirm-team">
                {panelistRows(specialists, catalog, locale, copy, unverifiedProviders).map((row) => (
                  <li key={row.role}>
                    {row.roleLabel}: {[row.tool, row.model, row.effort].filter(Boolean).join(' · ')}
                    {row.authUnverified ? loginUnverifiedBadge : null}
                  </li>
                ))}
              </ul>
              {panelists ? copy.recommendation.panelCustom : recommendation.panel_ranking_as_of
                ? fill(copy.recommendation.panelRanking, { date: recommendation.panel_ranking_as_of }) : null}
              {!panelists && onRestoreSavedPanelists && applySavedPanelists(savedPanelists, recommendation.panelists, providers, catalog) ? (
                <div>
                  <button type="button" className="guided-setup__button" disabled={controlsDisabled}
                    onClick={onRestoreSavedPanelists}>{copy.recommendation.panelRestoreLast}</button>
                </div>
              ) : null}
              {panelistsShareOneModel(specialists) ? (
                <p role="alert" className="guided-launch-bar__panel-hint">{copy.recommendation.panelSameModel}</p>
              ) : null}
            </div>
          ) : null}
          {mode === 'panel' && specialists.length && onPanelistsChange ? (
            <details className="guided-launch-bar__drawer guided-launch-bar__panel-editor">
              <summary>{copy.recommendation.panelEdit}{thisRunOnly}</summary>
              <p className="guided-launch-bar__drawer-note">{copy.recommendation.panelEditNote}</p>
              {specialists.map((member) => {
                const parsed = parseRoleSpec(`${member.provider}:${member.model}`, member.provider);
                const models = modelsForProvider(catalog.models, member.provider);
                const selectedModel = models.find((entry) => entry.id === parsed.model);
                const awaitingCatalog = !selectedModel && upgradedModels.current.has(`${member.provider}:${parsed.model}`);
                const efforts = awaitingCatalog ? [] : effortOptionsFor(selectedModel, member.provider, catalog.efforts);
                const label = copy.recommendation.panelPerspectives[member.perspective] ?? member.perspective;
                const change = (next: { provider?: string; model?: string; effort?: string }) =>
                  onPanelistsChange(assignPanelist(specialists, member.id, next, catalog));
                const showDshChannel = isDshProvider(member.provider) && groupedPanelChoices.dshChannels.length > 0;
                return (
                  <fieldset key={member.id} disabled={controlsDisabled} className="guided-launch-bar__role" aria-label={label}>
                    <span className="guided-launch-bar__role-name">{label}</span>
                    <label>{copy.lineup.provider}
                      <select className="guided-setup__input" value={groupedPanelChoices.selectedToolValue(member.provider)}
                        onChange={(event) => {
                          const nextProvider = groupedPanelChoices.resolveToolSelection(
                            event.currentTarget.value, member.provider,
                          );
                          change({ provider: nextProvider });
                        }}>
                        {groupedPanelChoices.toolOptions.map((opt) => (
                          <option key={opt.value} value={opt.value}>{opt.label}</option>
                        ))}
                      </select>
                    </label>
                    {showDshChannel ? (
                      <label>{copy.lineup.channel}
                        <select className="guided-setup__input" value={member.provider}
                          onChange={(event) => change({ provider: event.currentTarget.value })}>
                          {groupedPanelChoices.dshChannels.map((channel) => (
                            <option key={channel} value={channel}>{formatDshChannelLabel(channel, locale)}</option>
                          ))}
                        </select>
                      </label>
                    ) : null}
                    <div className="guided-launch-bar__field">
                      <label htmlFor={`${modelFieldId}-panelist-${member.id}`}>{copy.lineup.model}</label>
                      <ModelPicker
                        id={`${modelFieldId}-panelist-${member.id}`}
                        className="guided-setup__input"
                        options={modelOptionsFor(member.provider, models, parsed)}
                        sortContext={sortContext}
                        value={parsed.model}
                        allowCustom
                        ariaLabel={`${copy.lineup.model} ${label}`}
                        disabled={controlsDisabled}
                        locale={locale}
                        getOptionDisabledReason={pickerDisabledReason}
                        onChange={(value) => { if (value !== parsed.model) change({ model: value }); }}
                      />
                    </div>
                    {efforts.length || awaitingCatalog ? (
                      <label>{copy.lineup.effort}
                        <select className="guided-setup__input" value={parsed.effort} disabled={awaitingCatalog}
                          onChange={(event) => change({ effort: event.currentTarget.value })}>
                          {efforts.some((effort) => effort.id === parsed.effort) ? null : <option value={parsed.effort}>{parsed.effort || '—'}</option>}
                          {efforts.map((effort) => <option key={effort.id} value={effort.id}>{effortDisplayName(effort.id, effort.label, locale)}</option>)}
                        </select>
                      </label>
                    ) : <p className="guided-launch-bar__effort-none">{setup.effortUnsupported}</p>}
                  </fieldset>
                );
              })}
              {panelists ? (
                <>
                  <p role="status" className="guided-launch-bar__panel-hint">{copy.recommendation.panelSaveReminder}</p>
                  <button type="button" className="guided-setup__button" disabled={controlsDisabled}
                    onClick={() => onPanelistsChange(null)}>{copy.recommendation.panelReset}</button>
                </>
              ) : null}
            </details>
          ) : null}
          {panel.reason ? (
            <p id={panelHint} className="guided-launch-bar__panel-hint">
              {copy.recommendation.panelUnavailable}{panel.reason}
            </p>
          ) : recommendation.missing_panelists?.length ? (
            <p className="guided-launch-bar__panel-hint">
              {fill(copy.recommendation.panelPartial, {
                names: recommendation.missing_panelists.map(formatProviderDisplay).join(', '),
              })}
            </p>
          ) : null}
          {mode === 'panel' && crossReview ? (
            <div className="guided-launch-bar__cross-review">
              <label className="guided-launch-bar__panel-switch">
                <Switch ref={crossReviewSwitch} checked={!!pendingSnapshot || crossReview.confirmation.enabled}
                  aria-labelledby={crossReviewLabel} aria-describedby={crossReviewHelp}
                  disabled={controlsDisabled || reason !== null}
                  onCheckedChange={(enabled) => {
                    if (!enabled) crossReview.dispatch({ type: 'cancel' });
                    else if (snapshot) crossReview.dispatch({ type: crossReview.updatedPlan ? 'serverPlanChanged' : 'open', snapshot });
                  }} />
                <span id={crossReviewLabel} className="guided-launch-bar__panel-title">{crossReviewCopy.switchLabel}</span>
                {thisRunOnly}
              </label>
              <p id={crossReviewHelp} className="guided-launch-bar__panel-help">
                {reason ? crossReviewCopy.ineligibleReasons[reason] : snapshot && (
                  <>
                    {copy.recommendation.crossReviewHelp}{' '}
                    <span className="guided-launch-bar__cross-review-calls">
                      {crossReviewCopy.plannedCallsChange(plannedCalls(snapshot.seats.length, 0, false), snapshot.planned_calls)}
                    </span>
                  </>
                )}
              </p>
              {crossReview.updatedPlan && !crossReview.confirmation.enabled ? (
                <p role="status" className="guided-launch-bar__panel-hint">{crossReviewCopy.planChanged}</p>
              ) : null}
              {crossReviewConfirm ? (
                <CrossReviewConfirmModal open snapshot={crossReviewConfirm.snapshot}
                  seatRows={panelistRows(seatSpecialists(crossReviewConfirm.snapshot), catalog, locale, copy)}
                  synthesizerLabel={synthesizerLabel(crossReviewConfirm.snapshot, catalog, locale, copy)}
                  limits={runLimits ?? limitsCopy.unavailable} returnFocusTo={crossReviewSwitch}
                  onConfirm={(confirmed) => crossReview.dispatch({ type: 'confirm', snapshot: confirmed })}
                  onCancel={() => crossReview.dispatch({ type: 'cancel' })} />
              ) : null}
            </div>
          ) : null}
        </div>
      </div>
      <ActionDock primaryClassName="guided-launch-bar__launch" yieldPrimary={yieldPrimary}
        summary={launchResult && <>{status}{launchResult.pendingCount > 0 && <> &middot; {copy.readiness.pendingCount.replace('{count}', String(launchResult.pendingCount))}</>}</>}
        secondaryActions={
          <button type="button" className="guided-launch-bar__link" aria-expanded={!collapsed}
            onClick={() => setCollapsed(!collapsed)}>{copy.recommendation.title}</button>
        }
        primary={dockReason && !busy && !yieldPrimary ? { label, reason: dockReason }
          : {
            label, disabled: launchDisabled || !active || !primary,
            onClick: () => { if (!yieldPrimary && !launchDisabled) onLaunch(); },
          }} />

      {confirmation ? (
        <Modal open title={copy.launch.confirmTitle} onClose={cancelConfirmation}>
        <section className="guided-launch-bar__confirm" data-confirm-open="true" aria-label={copy.launch.confirmTitle}>
          <dl className="guided-launch-bar__facts">
            <dt>{copy.launch.confirmDocument}</dt>
            <dd><MarkdownInline text={confirmation.title} locale={locale} /></dd>
            {confirmation.start ? (
              <>
                <dt>{copy.launch.confirmStart}</dt>
                <dd data-launch-start="true"><LaunchStartFact start={confirmation.start} copy={copy.launch} /></dd>
              </>
            ) : null}
            <dt>{copy.launch.confirmTeam}{thisRunOnly}</dt>
            <dd>
              <ul className="guided-launch-bar__confirm-team">
                {confirmation.team.map((row) => (
                  <li key={row.role}>{row.roleLabel}: {[row.tool, row.model, row.effort || '—'].join(' · ')}</li>
                ))}
              </ul>
            </dd>
            {sceneModeOn ? (
              <>
                <dt>{copy.lineup.sceneMode.settings.switchLabel}</dt>
                <dd data-scene-confirm-note="true">{copy.lineup.sceneMode.launchLine}</dd>
              </>
            ) : null}
            <dt>{copy.launch.confirmMode}{thisRunOnly}</dt>
            <dd>{confirmation.mode}</dd>
            <dt>{copy.launch.confirmFlow}{thisRunOnly}</dt>
            <dd>
              <p>{confirmation.flow.text}</p>
              {confirmation.flow.reason ? <p>{confirmation.flow.reason}</p> : null}
            </dd>
            <dt><Term id="budget-profile">{copy.launch.confirmBudget}</Term><span className="guided-launch-bar__scope">{copy.launch.projectDefault}</span></dt>
            <dd>
              {confirmation.budget}
              {onOpenBudget && (phase.policy || confirmation.limits === undefined) ? (
                <button type="button" data-open-budget className="guided-launch-bar__link" onClick={onOpenBudget}>{copy.launch.changeBudget}</button>
              ) : null}
            </dd>
            {!phase.policy && confirmation.limits !== undefined ? (
              <>
                <dt data-run-limits>{limitsCopy.title}<span className="guided-launch-bar__scope">{copy.launch.projectDefault}</span></dt>
                <dd data-run-limits>
                  {confirmation.limits}
                  {onOpenBudget ? (
                    <button type="button" data-open-limits className="guided-launch-bar__link" onClick={onOpenBudget}>
                      {copy.launch.changeBudget}
                    </button>
                  ) : null}
                </dd>
              </>
            ) : null}
            <dt>
              {copy.launch.approvalPolicy}
              {policyScope}
            </dt>
            <dd data-approval-confirm-preset={effectivePreset}>
              {effectivePreset ? policyCopy.presets[effectivePreset] : policyCopy.unavailable}
            </dd>
            {effectiveGates ? (
              <>
                <dt>{policyCopy.enabledGates}</dt>
                <dd>
                  <ul className="guided-launch-bar__confirm-gates">
                    {APPROVAL_GATES.filter((gate) => effectiveGates.includes(gate))
                      .map((gate) => <li key={gate}>{policyCopy.kindLabels[gate]}</li>)}
                  </ul>
                </dd>
              </>
            ) : null}
          </dl>
          <p className="guided-launch-bar__hard-floor">{phase.policy ? messages.unattended.description : policyCopy.hardFloor}</p>
          {phase.card}
          {!locked && !savedLaunch && upgradeContext && upgradeSession && onUpgradesApplied ? (
            <UpgradeNotice key={upgradeQueryKey}
              context={upgradeContext} session={upgradeSession}
              pending={pending} applying={applying} onReplace={runReplace} refreshRequested={refreshRequested}
              onCatalogUpdated={onCatalogUpdated} onTargets={syncMissingTargets} />
          ) : null}
          {repairPreview ? <RepairPreviewSection view={repairPreview} locale={locale} disabled={pending || applying}
            scope={thisRunOnly} /> : null}
          {bindings ? (
            <section className="guided-launch-bar__bindings" aria-label={copy.launch.bindingsTitle}>
              <h4>{copy.launch.bindingsTitle}</h4>
              <p>{copy.launch.bindingsNote}</p>
              {bindings.status !== 'ready' ? <p role="status">{{
                loading: copy.launch.bindingsLoading, unavailable: copy.launch.bindingsUnavailable, none: copy.launch.bindingsNone,
              }[bindings.status]}</p> : null}
              {bindings.status === 'ready' && !bindings.rows.length ? <p>{copy.launch.bindingsNoBinding}</p> : null}
              {bindings.rows.length > 0 ? <table aria-label={copy.launch.bindingsTitle}><tbody>
                {bindings.rows.map((row, position) => {
                  const change = (commands: string[]) => {
                    if (bindings.rows.some((other) => other !== row && other.criterion_index === row.criterion_index)) {
                      onBindingRowChange?.(row.criterion_index, commands, row.criterion_text);
                    } else onBindingRowChange?.(row.criterion_index, commands);
                  };
                  const readOnly = pending || !onBindingRowChange;
                  return <tr key={`${row.criterion_index}-${position}`}>
                    <th scope="row">
                      {hasBlockMarkdown(row.criterion_text) ? (
                        <>
                          <span>{row.criterion_index}. </span>
                          <MarkdownView markdown={row.criterion_text} locale={locale} compact />
                        </>
                      ) : (
                        <>
                          {row.criterion_index}. <MarkdownInline text={row.criterion_text} locale={locale} />
                        </>
                      )}
                    </th>
                    <td>
                      {bindings.commands.map((command) => (
                        <label key={command}><input type="checkbox" checked={row.gate_commands.includes(command)}
                          disabled={readOnly} onChange={(event) => change(event.currentTarget.checked
                            ? [...row.gate_commands, command] : row.gate_commands.filter((entry) => entry !== command))} />
                          <code>{command}</code></label>
                      ))}
                      {row.gate_commands.length === 0 ? <p>{copy.launch.bindingsNoBinding}</p> : null}
                      <button type="button" className="guided-launch-bar__link" disabled={readOnly || !row.gate_commands.length}
                        onClick={() => change([])}>{copy.launch.bindingsClear}</button>
                    </td>
                  </tr>;
                })}
              </tbody></table> : null}
            </section>
          ) : null}
          {confirmation.missingSections ? (
            <p className="guided-launch-bar__confirm-warning" role="alert">{confirmation.missingSections}</p>
          ) : null}
          {confirmation.error ? (
            <p className="guided-launch-bar__confirm-warning" role="alert">{confirmation.error}</p>
          ) : null}
          <div data-launch-policy-slot="true">{policySlot}</div>
          <div className="guided-launch-bar__confirm-actions">
            <button type="button" className="guided-setup__button" disabled={pending || applying} onClick={cancelConfirmation}>
              {copy.launch.back}
            </button>
            <button type="button" className="guided-launch-bar__confirm-start" data-primary="true"
              disabled={launchDisabled || phase.blocked}
              onClick={() => {
                const fields: LaunchApprovalFields = savedLaunch ?? {
                  ...(approvalOverride !== undefined && { approval_policy: approvalOverride }),
                  ...(phase.fields && { unattended: phase.fields }),
                };
                if (!savedLaunch) approval?.prepare(fields);
                onConfirm?.(fields);
              }}>
              {pending ? copy.launch.launching : copy.launch.confirm}
            </button>
          </div>
        </section>
        </Modal>
      ) : null}
    </section>
  );
}
