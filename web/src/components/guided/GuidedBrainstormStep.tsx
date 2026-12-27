import { Term } from '../term/Term';
import { deviceReducesMotion } from '../../lib/motion';
import './GuidedBrainstormStep.css';
import { flushSync } from 'react-dom';
import { memo, useReducer, useCallback, useDeferredValue, useEffect, useEffectEvent, useId, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import {
  ApiError,
  BatonApiClient,
  type BlueprintCard,
  type BrainstormChatRequest,
  type BrainstormMessage,
  type BrainstormTurnResult,
  type ChecklistId,
  type ChecklistItem,
  type CriterionBindingInput,
  type GuidedSession,
  type L0ModelsResult,
  type LaunchNotReadyEntry,
  type PanelSpecialist,
  type ProjectSize,
  type ProposeBindingsResponse,
  RepairPlanChangedError,
  type RecommendedLineup,
  type RepairSnapshot,
  type RfcCheckHint,
  type RoleFallbackWarning,
  type SavedLineupProfile,
  type WorkflowLineup,
  type WorkflowMode,
  type WorkflowRecommendation,
} from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { translateRole } from '../../i18n/presets';
import { formatRunLimitsSummary } from '../../i18n/runLimits';
import type { LabLineupHandoff } from '../lab/labLineup';
import { applyLabLineup } from './labLineupBridge';
import { checkRfcReadiness } from '../../api/offlineRfc';
import type { LaunchBase, SceneModeResponse, SceneTable } from '../../api/client';
import type { BudgetProfile, RunLimits } from '../../types/graph';
import { decideRfcSkip } from '../inspector/launchWizard';
import { translateRfcSection } from '../inspector/wizard/messages';
import { RfcStep, useRfcDraft } from '../inspector/wizard/RfcStep';
import { mergeDraftIntoComposer } from '../inspector/wizard/rfcDraftTools';
import { localizeGuidedError } from './guidedErrors';
import scenarioList from './brainstormScenarios.json';
import { MarkdownView, MarkdownInline } from '../ui/MarkdownView';
import { Button } from '../ui/button';
import { Modal } from '../ui/Modal';
import { subscribeBlueprintCarryIn } from '../../lib/blueprintCarryIn';
import { cooldownProviderSet } from '../../lib/providerQuota';
import { summarizeLaunchPolicy, type LaunchLineupLike } from '../../lib/launchPolicy';
import type { LaunchPolicySlotProps } from './LaunchPolicySlot';
import { applySavedPanelists, flowLine, GuidedLaunchBar, launchConfirmation, type LaunchBindings, type LaunchShellProps, type LaunchStart, type LaunchUpgradeContext, panelistsShareOneModel, requestFlow, type UpgradedSelection, useLaunchPanel } from './GuidedLaunchBar';
import { BUILTIN_MODEL_CATALOG, matchSavedProfile } from './GuidedSetupStep';
import { L0ModelSwitcher } from './L0ModelSwitcher';
import { repairLaunchFields, repairSlotRows, useRepairPreview, type RepairPreviewFetch, type RepairPreviewView } from './repairPreview';
import { createLaunchRequestId, isSessionConflictError, openRfcEditor, PendingLaunchConflict, useGuidedSession, type GuidedSessionApi, type GuidedSessionState } from './useGuidedSession';
import {
  browserStorage,
  isTypewriterOn,
  loadTypewriterPref,
  saveTypewriterPref,
  TYPEWRITER_CHANGE,
  TYPEWRITER_STORAGE_KEY,
  useTypewriterPref,
  type KeyValueStore,
} from './typewriterStore';
export { browserStorage, loadTypewriterPref, saveTypewriterPref, TYPEWRITER_CHANGE, TYPEWRITER_STORAGE_KEY };

/** The two backend calls this step needs; inject a fake in tests or the App's shared client. */
export interface GuidedBrainstormApi {
  brainstormChat(payload: BrainstormChatRequest): Promise<BrainstormTurnResult>;
  startRun(payload: LaunchPayload): Promise<{ run_id: string; warnings?: RoleFallbackWarning[]; session_revision?: number }>;
  /** Read-only repair path for the confirmation; without it a launch keeps the conservative baseline. */
  previewRepair?: RepairPreviewFetch;
  /** Read-only: the commit a launch would start from; without it the confirmation does not mention it. */
  getLaunchBase?(): Promise<LaunchBase>;
}

export interface BrainstormScenario {
  id: string;
  title_en: string;
  title_zh: string;
  prompt_en: string;
  prompt_zh: string;
}

/** Backend `brainstorm.SCENARIOS` (src/vibebaton/brainstorm.py); a backend test keeps this JSON equal to it. */
export const BRAINSTORM_SCENARIOS: readonly BrainstormScenario[] = scenarioList;

/** Examples shown on the opening screen; the rest sit under "More ideas". */
export const FEATURED_SCENARIO_IDS: readonly string[] = ['new_feature', 'bug_fix', 'ui_redesign', 'not_sure'];
const FEATURED_SCENARIO_ID_SET = new Set(FEATURED_SCENARIO_IDS);
const FEATURED_SCENARIOS: readonly BrainstormScenario[] = BRAINSTORM_SCENARIOS.filter((item) => FEATURED_SCENARIO_ID_SET.has(item.id));
const OTHER_SCENARIOS: readonly BrainstormScenario[] = BRAINSTORM_SCENARIOS.filter((item) => !FEATURED_SCENARIO_ID_SET.has(item.id));

export const CHECKLIST_IDS: readonly ChecklistId[] = ['what', 'who', 'scope', 'limits', 'done'];
const EDIT_PREFIXES = Object.values(MESSAGES).flatMap(({ guided: { brainstorm } }) =>
  CHECKLIST_IDS.map((id) => brainstorm.editPrefill(brainstorm.items[id])));

/** The Guided page's L0 role; its lineup choice also drives the brainstorm. */
const L0_ROLE = 'brainstorm_and_final_gate';

/** Return a new transcript with one turn appended; the input array is never mutated. */
export function appendTurn(
  messages: readonly BrainstormMessage[],
  role: BrainstormMessage['role'],
  content: string,
): BrainstormMessage[] {
  return [...messages, { role, content }];
}

const MemoModelSwitcher = memo(L0ModelSwitcher);

/** One chat turn in the brainstorm transcript; assistant replies render as Markdown. */
export const BrainstormTurn = memo(function BrainstormTurn({ message, respondingModel, modelLabel, streaming = false }: {
  message: BrainstormMessage; respondingModel?: string | null; modelLabel?: string; streaming?: boolean;
}) {
  return (
    <li className={`guided-brainstorm__turn guided-brainstorm__turn--${message.role}`}>
      {message.role === 'assistant' ? <>
        {modelLabel ? <small className="guided-brainstorm__model">{modelLabel}: {respondingModel || MESSAGES.en.guided.m3.brainstorm.modelUnknown}</small> : null}
        <MarkdownView markdown={message.content} breaks streaming={streaming} />
      </> : message.content}
    </li>
  );
});

/** Display only: a long preview may trail the editor, so each key shows without waiting for it. */
function RfcPreview({ markdown }: { markdown: string }) {
  const shown = useDeferredValue(markdown);
  return <div className="guided-brainstorm__rfc" aria-busy={shown !== markdown}><MarkdownView markdown={shown} /></div>;
}

/** Protect the visible online draft when a later live turn returns a retryable failure. */
export function selectBrainstormResult(previous: BrainstormTurnResult | null, incoming: BrainstormTurnResult) {
  const failed = incoming.retryable === true || (!!previous && !previous.offline && incoming.offline);
  return { turn: failed && previous ? previous : incoming, retryError: failed ? incoming.error || 'Online request failed.' : null };
}

/** Share one in-flight launch, including the persistence and key preparation. */
export function createLaunchFlight() {
  let current: Promise<string> | null = null;
  return (launch: () => Promise<string>): Promise<string> => {
    if (current) return current;
    const operation = launch();
    current = operation;
    void operation.finally(() => { if (current === operation) current = null; }).catch(() => {});
    return operation;
  };
}

/** Launch is allowed only once the backend marks the blueprint ready. */
export function canLaunch(card: BlueprintCard | null): boolean {
  return card?.ready_to_launch === true;
}

/** Send a conversation that already ends with the user turn; append the reply. */
async function chat(
  api: Pick<GuidedBrainstormApi, 'brainstormChat'>,
  withUser: BrainstormMessage[],
  scenario: string | null,
  locale?: Locale,
  lineup?: Pick<RecommendedLineup, 'roles' | 'model_overrides'>,
  context?: Pick<BrainstormChatRequest, 'requested_l0_model' | 'revision_context' | 'failure_context' | 'previous_lineup'>,
): Promise<{ messages: BrainstormMessage[]; turn: BrainstormTurnResult }> {
  const payload: BrainstormChatRequest = locale ? { messages: withUser, scenario, locale } : { messages: withUser, scenario };
  // Run the brainstorm on the L0 model picked in Workspace: its explicit spec, else just its provider.
  const l0Spec = lineup?.model_overrides?.[L0_ROLE];
  const l0Provider = lineup?.roles[L0_ROLE];
  if (context) Object.assign(payload, context);
  else if (l0Spec) payload.model_overrides = { [L0_ROLE]: l0Spec };
  else if (l0Provider) payload.role_providers = { [L0_ROLE]: l0Provider };
  const turn = await api.brainstormChat(payload);
  return { messages: appendTurn(withUser, 'assistant', turn.reply), turn };
}

/** One chat round-trip: append the user turn, ask the partner, append its reply. */
export async function sendBrainstormTurn(
  api: Pick<GuidedBrainstormApi, 'brainstormChat'>,
  messages: readonly BrainstormMessage[],
  input: string,
  scenario: string | null,
  locale?: Locale,
  lineup?: Pick<RecommendedLineup, 'roles' | 'model_overrides'>,
  context?: Pick<BrainstormChatRequest, 'requested_l0_model' | 'revision_context' | 'failure_context' | 'previous_lineup'>,
): Promise<{ messages: BrainstormMessage[]; turn: BrainstormTurnResult }> {
  return chat(api, appendTurn(messages, 'user', input), scenario, locale, lineup, context);
}

/** The transcript to resend on retry: the trailing assistant reply is dropped, the user turn is kept once. */
export function retryTranscript(messages: readonly BrainstormMessage[]): BrainstormMessage[] | null {
  const trimmed = messages[messages.length - 1]?.role === 'assistant' ? messages.slice(0, -1) : [...messages];
  return trimmed[trimmed.length - 1]?.role === 'user' ? trimmed : null;
}

/** Resend the last user turn (after a failed live turn) without adding it again. */
export async function retryBrainstormTurn(
  api: Pick<GuidedBrainstormApi, 'brainstormChat'>,
  messages: readonly BrainstormMessage[],
  scenario: string | null,
  locale?: Locale,
  lineup?: Pick<RecommendedLineup, 'roles' | 'model_overrides'>,
  context?: Pick<BrainstormChatRequest, 'requested_l0_model' | 'revision_context' | 'failure_context' | 'previous_lineup'>,
): Promise<{ messages: BrainstormMessage[]; turn: BrainstormTurnResult }> {
  const transcript = retryTranscript(messages);
  if (!transcript) throw new Error('Nothing to retry.');
  return chat(api, transcript, scenario, locale, lineup, context);
}

// ---- Opening examples and editing -------------------------------------------------------------

/** Clicking an example fills the input unless the user already wrote something of their own. */
export function applyExample(current: string, example: string): string {
  const text = current.trim();
  const isExample = BRAINSTORM_SCENARIOS.some((item) => item.prompt_en === text || item.prompt_zh === text);
  return text === '' || isExample ? example : current;
}

/** Prefill for "Change": replaces an earlier change prefix, keeps whatever else the user typed. */
export function editPrefill(current: string, prefix: string, knownPrefixes: readonly string[]): string {
  const previous = knownPrefixes.find((known) => current.startsWith(known));
  return prefix + current.slice(previous?.length ?? 0);
}

/** Enter sends, Shift+Enter adds a line, and nothing sends while an IME is composing. */
export function shouldSubmitOnKey(event: { key: string; shiftKey: boolean; isComposing?: boolean; keyCode?: number }): boolean {
  return event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229;
}

// ---- Checklist --------------------------------------------------------------------------------

/** The five items in order; missing ones count as open. */
export function normalizeChecklist(turn: BrainstormTurnResult | null): ChecklistItem[] {
  const items = new Map((turn?.guide?.checklist ?? []).map((item) => [item.id, item]));
  return CHECKLIST_IDS.map((id) => items.get(id) ?? { id, status: 'open', value: '' });
}

export function checklistProgress(items: readonly ChecklistItem[]): { clear: number; assumed: number; total: number } {
  return {
    clear: items.filter((item) => item.status === 'clear').length,
    assumed: items.filter((item) => item.status === 'assumed').length,
    total: items.length,
  };
}

/** Plain-language reason the build cannot start yet, or null when it can. */
export function notReadyReason(
  turn: BrainstormTurnResult | null,
  lineupReady: boolean,
  labels: Pick<BrainstormLabels, 'notReadyMissing' | 'notReadyCheck' | 'notReadyLineup' | 'items'>,
  separator: string,
): string | null {
  if (!turn) return null;
  if (!lineupReady) return labels.notReadyLineup;
  if (canLaunch(turn.blueprint)) return null;
  const open = normalizeChecklist(turn).filter((item) => item.status === 'open');
  if (open.length > 0) return labels.notReadyMissing(open.map((item) => labels.items[item.id]).join(separator));
  return labels.notReadyCheck;
}

// ---- Waiting and typing -----------------------------------------------------------------------

export type WaitingPhase = 'understanding' | 'drafting' | 'slow';

/** 0-5 s: reading the idea; then drafting (usually 10-40 s); past 45 s: slower than usual. */
export function waitingPhase(elapsedMs: number): WaitingPhase {
  if (elapsedMs < 5000) return 'understanding';
  if (elapsedMs < 45000) return 'drafting';
  return 'slow';
}

export const TYPEWRITER_MIN_MS = 2000;
export const TYPEWRITER_MAX_MS = 4000;
const TYPEWRITER_MAX_FRAMES = 60;
// One CJK character, a run of whitespace, or a word with its trailing spaces.
const TYPEWRITER_TOKEN = /[　-鿿＀-￯]|\s+|[^\s　-鿿＀-￯]+\s*/g;

/**
 * Growing prefixes of `text` (the last one is the full text) and the delay between them, so a
 * reply of any length plays in about 2-4 seconds.
 */
export function typewriterFrames(text: string): { frames: string[]; intervalMs: number } {
  let end = 0;
  const ends = (text.match(TYPEWRITER_TOKEN) ?? []).map((token) => (end += token.length));
  if (ends.length <= 1) return { frames: [text], intervalMs: 0 };
  const count = Math.min(ends.length, TYPEWRITER_MAX_FRAMES);
  const frames = Array.from({ length: count }, (_, index) =>
    text.slice(0, ends[Math.round(((index + 1) * ends.length) / count) - 1]));
  const duration = Math.min(TYPEWRITER_MAX_MS, Math.max(TYPEWRITER_MIN_MS, text.length * 20));
  return { frames, intervalMs: Math.round(duration / count) };
}

// ---- Local persistence ------------------------------------------------------------------------

export interface SavedBrainstorm {
  messages: BrainstormMessage[];
  scenario: string | null;
  turn: BrainstormTurnResult | null;
}

const STORAGE_PREFIX = 'vibebaton.guided.blueprint.v1:';

export function brainstormStorageKey(projectPath: string): string {
  return STORAGE_PREFIX + projectPath;
}

function isMessage(value: unknown): value is BrainstormMessage {
  const item = value as BrainstormMessage | null;
  return !!item && (item.role === 'user' || item.role === 'assistant') && typeof item.content === 'string';
}

function isTurn(value: unknown): value is BrainstormTurnResult {
  const turn = value as BrainstormTurnResult | null;
  return !!turn && typeof turn.reply === 'string' && typeof turn.rfc_markdown === 'string'
    && !!turn.blueprint && typeof turn.blueprint === 'object'
    && !!turn.guide && Array.isArray(turn.guide.checklist) && Array.isArray(turn.guide.options);
}

/** Read the saved conversation of a project; broken or foreign data is ignored. */
export function loadBrainstorm(storage: KeyValueStore | null, projectPath: string): SavedBrainstorm | null {
  try {
    const raw = storage?.getItem(brainstormStorageKey(projectPath));
    if (!raw) return null;
    const data = JSON.parse(raw) as Partial<SavedBrainstorm>;
    if (!Array.isArray(data.messages) || !data.messages.every(isMessage) || data.messages.length === 0) return null;
    return {
      messages: data.messages,
      scenario: typeof data.scenario === 'string' ? data.scenario : null,
      turn: isTurn(data.turn) ? data.turn : null,
    };
  } catch {
    return null;
  }
}

export function saveBrainstorm(storage: KeyValueStore | null, projectPath: string, state: SavedBrainstorm): void {
  try {
    storage?.setItem(brainstormStorageKey(projectPath), JSON.stringify(state));
  } catch {
    // Storage full or blocked: the conversation simply is not kept across reloads.
  }
}

export function clearBrainstorm(storage: KeyValueStore | null, projectPath: string): void {
  try {
    storage?.removeItem(brainstormStorageKey(projectPath));
  } catch {
    // Nothing to clean up when storage is unavailable.
  }
}

// ---- Component --------------------------------------------------------------------------------

let sharedClient: BatonApiClient | null = null;

function defaultApi(): GuidedBrainstormApi {
  if (!sharedClient) {
    sharedClient = new BatonApiClient();
    // Guided Studio only runs against the local server; the App normally injects its own client.
    sharedClient.mode = 'local';
  }
  return sharedClient;
}

type BrainstormLabels = (typeof MESSAGES)['en']['guided']['brainstorm'];

export type LineupDraft = Pick<SavedLineupProfile, 'roles' | 'model_overrides' | 'panelists'>;

export interface GuidedBrainstormStepProps extends Omit<LaunchShellProps, 'policySlot'> {
  policySlot?: LaunchShellProps['policySlot'] | ((props: Omit<LaunchPolicySlotProps, 'locale' | 'onToggle'>) => React.ReactNode);
  subscriptionOnly?: boolean;
  onResetSubscriptionOnly?: () => void;
  quotas?: readonly import('./QuotaStatus').QuotaRowInput[] | null;
  fallbacks?: LaunchLineupLike['fallbacks'];
  billingKinds?: LaunchLineupLike['billingKinds'];
  firstUse?: import('./GuidedWorkbench').FirstUseState;
  onLastUsedSaved?(): void;
  lineupEditorRequested?: boolean;
  onLineupEditorOpened?(): void;
  upgradeClient?: LaunchUpgradeContext['client'] & Pick<BatonApiClient, 'getSceneMode'>;
  upgradeSession?: import('./GuidedWorkbench').ModelUpgradeSession;
  labLineup?: (LabLineupHandoff & { token: number }) | null;
  /** A draft carried from the paste fast lane; a new token appends it to the unsent composer text once. */
  carriedDraft?: { text: string; token: string };
  /** Workspace verification candidates for the paste lane's draft actions; null when unavailable. */
  hints?: readonly RfcCheckHint[] | null;
  /** If supplied, the host returns the paste draft and its token through `carriedDraft`. */
  onCarryDraft?(draft: string): void;
  onLabLineupApplied?: (kept: string[]) => void;
  onLaunchStateChange?: (state: { providers: readonly string[]; customized: boolean; hasPendingLaunch: boolean } | null) => void;
  defaultsVersion?: number;
  providersVersion?: number;
  /** This project has no config of its own yet, so the launch bar says the default lineup is used. */
  configIsDefault?: boolean;
  locale: Locale;
  lineup: RecommendedLineup;
  /** Warnings accompany a successful launch when a role starts on its ready fallback. */
  onLaunched(runId: string, warnings?: readonly RoleFallbackWarning[]): void;
  /** Provider ids whose tool is ready but whose sign-in could not be verified. */
  authUnverified?: readonly string[];
  api?: GuidedBrainstormApi;
  /** Current project folder; the conversation is kept per project in localStorage. */
  projectPath?: string | null;
  /** Inject the workspace-scoped services when embedding the step. */
  services?: GuidedBrainstormServices;
  /** Share the workspace session owner with the workbench. */
  guidedSession?: GuidedSessionState;
  workspaceSwitchPending?: boolean;
  onBusyChange?(busy: boolean): void;
  formatRetention?: { retained: boolean; onChange(retain: boolean): void };
  suppressPrimary?: boolean;
  /** The host routes a stopped parent's launch through the lineage revision API. */
  allowReplanLaunch?: boolean;
  /** Opens the place where the project budget is changed (linked from the launch confirmation). */
  onOpenBudget?(): void;
  sceneTable?: SceneTable | null;
  onSceneModeUpdated?(sceneMode: SceneModeResponse): void;
  onOpenSceneSettings?(): void;
  launchBlockCode?: string;
  lineupDraftRef?: React.RefObject<LineupDraft | null>;
  /** Why the workspace cannot build right now (readiness is blocked); starting stays disabled while set. */
  launchBlock?: string | null;
  /** Checks readiness again right before a new launch; false stops it before anything is saved or sent. */
  checkReadiness?(lineup: WorkflowLineup): Promise<boolean>;
}

export type GuidedBrainstormServices = GuidedSessionApi & Pick<BatonApiClient,
  'getL0Models' | 'getModelCatalog' | 'getLineupProfiles' | 'saveLineupProfile' | 'deleteLineupProfile' | 'saveLastUsedLineup'
  | 'checkRfc' | 'recommendBlueprint' | 'getRolesConfig'>
  & Partial<Pick<BatonApiClient, 'formatRfc' | 'proposeBindings' | 'getRunRfc'>>;

function defaultServices(): GuidedBrainstormServices {
  defaultApi();
  return sharedClient!;
}

/** What a Guided launch sends besides its request ID; the confirmation is rendered from this same object. */
export interface LaunchRequest {
  subscription_only?: boolean;
  rfc_markdown: string;
  mode: WorkflowMode;
  lineup: WorkflowLineup;
  preset: string | null;
  /** Present only when this run would otherwise use the lean flow. */
  lean_flow?: false;
  /** Present only when the user chose the panel's specialists for this run. */
  panelists?: PanelSpecialist[];
  criterion_bindings?: CriterionBindingInput[];
  scenes?: SceneTable;
  /** Present only when the run stops for a confirmation once its plan is ready. */
  pause_after_plan?: true;
  /** Added at confirmation from the preview the user saw, and saved with the pending launch for replays. */
  allow_repair_effort_step_up?: boolean;
  repair_snapshot?: RepairSnapshot;
}
export type LaunchPayload = LaunchRequest & { launch_request_id: string };

/** A saved chat recommendation predates facts reported later: a small project's flow, or who is on the panel. */
export function isStaleRecommendation(recommendation: WorkflowRecommendation): boolean {
  return (recommendation.size === 'small' && !recommendation.flow)
    || recommendation.panelists === undefined || recommendation.panel_blocked === undefined;
}

/**
 * A recommendation without a flow is replaced as before. One that only lacks the panel facts keeps
 * everything else and takes just them (empty values when the server reports none, so it is asked once).
 */
export function refreshedRecommendation(current: WorkflowRecommendation | null,
  next: WorkflowRecommendation): WorkflowRecommendation {
  const panel = { panelists: next.panelists ?? [], panel_blocked: next.panel_blocked ?? null,
    panel_ranking_as_of: next.panel_ranking_as_of ?? null };
  if (!current || (current.size === 'small' && !current.flow)) return { ...next, ...panel };
  return { ...current, ...panel };
}

// A refresh may change other slots. Keep a launch edit only while its source still occupies that slot.
function refreshLaunchScenes(previous: SceneTable | null, applied: SceneTable | null, current: SceneTable | null) {
  if (!previous || !current || !applied || previous === applied) return current;
  const next = structuredClone(current);
  for (const scene of Object.keys(current) as (keyof SceneTable)[]) {
    for (const lane of ['review', 'execute'] as const) {
      current[scene][lane].forEach((spec, index) => {
        if (previous[scene]?.[lane][index] === spec) next[scene][lane][index] = applied[scene][lane][index];
      });
    }
  }
  return next;
}

function hasNonEmptySceneSlot(scenes: SceneTable | null | undefined): scenes is SceneTable {
  if (!scenes) return false;
  return Object.values(scenes).some(
    (slots) => (slots?.review?.length ?? 0) > 0 || (slots?.execute?.length ?? 0) > 0,
  );
}

/** The request for the current choices: `lean_flow: false` only when the switch is off and the run would be lean. */
export function launchRequest(rfcMarkdown: string, lineup: WorkflowLineup, mode: WorkflowMode, preset: string | null,
  leanFlow: boolean, recommendation: Pick<WorkflowRecommendation, 'size' | 'flow'> | null,
  panelists: PanelSpecialist[] | null = null, bindings?: LaunchBindings,
  scenes: SceneTable | null = null, pauseAfterPlan = false): LaunchRequest {
  const boundRows = bindings?.rows.flatMap(({ criterion_index, criterion_text, gate_commands, source }) =>
    source !== 'none' && gate_commands.length ? [{ criterion_index, criterion_text, gate_commands: [...gate_commands], source }] : []);
  const request: LaunchRequest = { rfc_markdown: rfcMarkdown, mode, lineup, preset,
    ...(boundRows?.length ? { criterion_bindings: boundRows } : {}),
    ...(mode === 'panel' && panelists ? { panelists } : {}),
    ...(hasNonEmptySceneSlot(scenes) ? { scenes } : {}),
    ...(pauseAfterPlan ? { pause_after_plan: true as const } : {}) };
  return !leanFlow && requestFlow(request, recommendation)?.flow === 'lean' ? { ...request, lean_flow: false } : request;
}

interface BindingDraft extends LaunchBindings {
  rows: (LaunchBindings['rows'][number] & { proposed: readonly string[] })[];
}

function bindingDraft(response?: ProposeBindingsResponse): BindingDraft {
  if (response?.status !== 'proposed') {
    const status = response?.status === 'no_criteria' || response?.status === 'no_commands' ? 'none' : 'unavailable';
    return { status, commands: [], rows: [] };
  }
  const { commands } = response;
  const rows = response.criteria.map(({ index, text }) => {
    const proposal = response.bindings.find((row) => row.criterion_index === index && row.criterion_text === text);
    const proposed = commands.filter((command) => proposal?.gate_commands.includes(command));
    return { criterion_index: index, criterion_text: text, gate_commands: proposed, proposed,
      source: proposed.length ? 'human_confirmed' as const : 'none' as const };
  });
  return { status: 'ready', commands, rows };
}

function useBindingDraft(rfc: string | null, services: GuidedBrainstormServices) {
  const [cache, setCache] = useState(() => new Map<string, BindingDraft>());
  const draft = rfc === null ? undefined : cache.get(rfc);
  useEffect(() => {
    if (rfc === null || draft) return;
    const controller = new AbortController();
    const save = (response?: ProposeBindingsResponse) => {
      if (!controller.signal.aborted) setCache((previous) => new Map(previous).set(rfc, bindingDraft(response)));
    };
    const timer = setTimeout(() => { save(); controller.abort(); }, 60_000);
    async function load(markdown: string) {
      try { save(await services.proposeBindings?.(markdown, controller.signal)); }
      catch { save(); }
      finally { clearTimeout(timer); }
    }
    void load(rfc);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [rfc, services, draft]);

  function changeRow(index: number, commands: string[], text?: string) {
    if (rfc === null) return;
    setCache((previous) => {
      const current = previous.get(rfc);
      if (!current) return previous;
      const rows = current.rows.map((row) => {
        if (row.criterion_index !== index || (text !== undefined && row.criterion_text !== text)) return row;
        const selected = current.commands.filter((command) => commands.includes(command));
        const unchanged = selected.length === row.proposed.length && selected.every((cmd) => row.proposed.includes(cmd));
        const source: typeof row.source = !selected.length ? 'none' : unchanged ? 'human_confirmed' : 'human_edited';
        return { ...row, gate_commands: selected, source };
      });
      return new Map(previous).set(rfc, { ...current, rows });
    });
  }
  return { bindings: draft ?? { status: 'loading' as const, commands: [], rows: [] }, changeRow };
}

const PANEL_FAILURE_CODES = new Set([
  'synthesizer_not_configured', 'synthesizer_provider_unavailable',
  'synthesizer_credentials_missing', 'panelist_unavailable', 'panel_needs_two_models',
]);

function panelFailureCode(recommendation: WorkflowRecommendation | null): string | null {
  if (!recommendation) return null;
  // `panel_blocked` holds at every project size; the other codes are only reported for a large one.
  return [recommendation.panel_blocked ?? '', ...recommendation.explanation_codes, recommendation.reason_code]
    .find((code) => PANEL_FAILURE_CODES.has(code)) ?? null;
}

function replacementMap(current: Record<string, string>, next: Record<string, string>): Record<string, string | null> {
  return { ...Object.fromEntries(Object.keys(current).filter((key) => !(key in next)).map((key) => [key, null])), ...next };
}

function savedTurn(value: unknown): BrainstormTurnResult | null {
  try {
    const parsed: unknown = typeof value === 'string' ? JSON.parse(value) : value;
    return isTurn(parsed) ? parsed : null;
  } catch { return null; }
}

function turnFromSession(session: GuidedSession): BrainstormTurnResult | null {
  const draft = session.brainstorm.latest_rfc_draft;
  if (!draft.trim()) return null;
  const readiness = checkRfcReadiness(draft);
  const lastReply = [...session.brainstorm.messages].reverse().find((message) => message.role === 'assistant');
  const titleLine = draft.split(/\r?\n/).find((line) => line.startsWith('# '));
  const title = titleLine ? titleLine.slice(2).trim() : '';
  return {
    reply: lastReply?.content ?? '', rfc_markdown: draft,
    blueprint: { title, summary: '', deliverables: [], touched_areas: [], verification_plan: [],
      readiness_score: readiness.score, ready_to_launch: false },
    provider_used: null, offline: !session.brainstorm.has_online_draft && !session.active_run_id, error: null,
    guide: { question: '', options: [], checklist: session.brainstorm.checklist },
  };
}

function sameWorkspace(left: string, right: string): boolean {
  const normalize = (path: string) => path.replaceAll('\\', '/').replace(/\/+$/, '');
  const a = normalize(left);
  const b = normalize(right);
  return /^[A-Za-z]:\//.test(a) && /^[A-Za-z]:\//.test(b) ? a.toLowerCase() === b.toLowerCase() : a === b;
}

function savedLaunch(value: unknown): LaunchPayload | null {
  try {
    const item: unknown = typeof value === 'string' ? JSON.parse(value) : value;
    if (!item || typeof item !== 'object') return null;
    const payload = item as Partial<LaunchPayload>;
    return typeof payload.launch_request_id === 'string' && !!payload.launch_request_id
      && typeof payload.rfc_markdown === 'string' && !!payload.lineup && !!payload.mode
      ? payload as LaunchPayload : null;
  } catch { return null; }
}

function comparableRfc(text: string) {
  return text.trim().replace(/\r\n?/g, '\n');
}

function savedRevision(draft: GuidedSession['brainstorm']) {
  if (typeof draft.guided_revision !== 'string') return null;
  try {
    return JSON.parse(draft.guided_revision) as { run_id?: string; prior_rfc?: string; requested_changes?: string } | null;
  } catch { return null; }
}

/** Drafts can restore partial details. Only the workbench includes the source commit. */
export function formatReplanDetails(
  data: { run_summary?: unknown; failed_tasks?: unknown; last_errors?: unknown; current_sha?: unknown },
  source: 'draft' | 'workbench',
): string {
  const tasks = Array.isArray(data.failed_tasks) ? data.failed_tasks.map((task) => {
    if (!task || typeof task !== 'object') return '';
    const item = task as { id?: unknown; title?: unknown };
    const labels = [item.id, item.title].filter((part) => typeof part === 'string');
    return (source === 'workbench' ? labels.filter(Boolean) : labels).join(' — ');
  }) : [];
  const errors = data.last_errors && typeof data.last_errors === 'object'
    ? Object.entries(data.last_errors).map(([key, error]) => `${key}: ${String(error)}`) : [];
  const commit = source === 'workbench' && data.current_sha ? `SHA: ${data.current_sha}` : '';
  return [typeof data.run_summary === 'string' ? data.run_summary : '', ...tasks, ...errors, commit]
    .filter(Boolean).join('\n');
}

function replanFailure(session: GuidedSession | null): string {
  if (!session?.active_run_id || savedRevision(session.brainstorm)?.run_id === session.active_run_id) return '';
  const contexts = session.brainstorm.replan_contexts;
  if (!contexts || typeof contexts !== 'object') return '';
  const entry = (contexts as Record<string, unknown>)[session.active_run_id];
  try {
    const value = typeof entry === 'string' ? JSON.parse(entry) : entry;
    return value && typeof value === 'object' ? formatReplanDetails(value, 'draft') : '';
  } catch { return ''; }
}

function hasReplanParent(session: GuidedSession | null): boolean {
  if (!session?.active_run_id) return false;
  const contexts = session.brainstorm.replan_contexts;
  return !!contexts && typeof contexts === 'object' && !!(contexts as Record<string, unknown>)[session.active_run_id];
}

export function brainstormRequestContext(
  session: GuidedSession | null, prior: string, text: string, selected: string | null, automatic: string | null,
): Pick<BrainstormChatRequest, 'requested_l0_model' | 'revision_context' | 'failure_context' | 'previous_lineup'> {
  const failure = replanFailure(session);
  return {
    requested_l0_model: selected ?? automatic,
    ...(prior ? { revision_context: { prior_rfc: prior, requested_changes: text },
      ...(failure ? { failure_context: failure } : {}) } : {}),
    ...(session?.active_run_id && Object.keys(session.workflow.lineup.roles).length
      ? { previous_lineup: session.workflow.lineup } : {}),
  };
}

function withWorkflowLineup(base: RecommendedLineup, selection: WorkflowLineup, ready: boolean): RecommendedLineup {
  return { ...base, ready, roles: { ...selection.roles }, model_overrides: { ...selection.model_overrides },
    customized: selection.customized, remembered: selection.remembered, budget: selection.budget };
}

/** Chosen by hand for this run. Any other team is worked out again when Settings change. */
const editedHere = (team: Pick<WorkflowLineup, 'customized' | 'remembered'>) =>
  team.remembered === false || (team.customized === true && !team.remembered);

/** The recommendation has already revalidated and, where needed, repaired the previous team. */
export function initialWorkflow(
  recommendation: WorkflowRecommendation,
  session: GuidedSession | null,
  fallback: RecommendedLineup,
): { lineup: RecommendedLineup; mode: WorkflowMode; previousSize: ProjectSize | null; showSwitch: boolean } {
  const previous = session?.active_run_id ? session.workflow.lineup : null;
  const chosen = recommendation.lineup;
  const lineup = chosen ? withWorkflowLineup(fallback, chosen, true) : { ...fallback, ready: false };
  let mode = previous && session?.workflow.mode ? session.workflow.mode : recommendation.mode;
  if (mode === 'panel' && panelFailureCode(recommendation)) mode = 'overnight';
  const previousSize = previous?.size ?? null;
  return { lineup, mode, previousSize, showSwitch: !!previousSize && recommendation.size_changed === true };
}

/** Persist the exact launch payload before dispatch, and reuse it after an uncertain result. */
export async function startKeyedLaunch(options: {
  api: Pick<GuidedBrainstormApi, 'startRun'>;
  session: GuidedSession;
  persistence: Pick<GuidedSessionState, 'save' | 'flush' | 'ensureLaunchRequestId' | 'syncRevision'>;
  pending: LaunchPayload | null;
  /** Exactly what the confirmation showed; ignored when a pending payload is replayed. */
  request: LaunchRequest;
  onPrepared(payload: LaunchPayload): void;
  /** Called after a successful start, with the fallback warnings the server returned. */
  onWarnings?(warnings: readonly RoleFallbackWarning[]): void;
}): Promise<string> {
  const { api, session, persistence } = options;
  let payload = options.pending;
  if (!payload) {
    if (session.active_run_id && session.workflow.guided_launch_parent !== session.active_run_id) {
      persistence.save({ workflow: { launch_request_id: null, guided_launch_parent: session.active_run_id } });
    }
    const requestId = await persistence.ensureLaunchRequestId();
    payload = { ...options.request, launch_request_id: requestId };
    persistence.save({ workflow: { guided_pending_launch: JSON.stringify(payload), guided_launch_parent: session.active_run_id } });
    await persistence.flush();
    options.onPrepared(payload);
  }
  const result = await api.startRun(payload);
  if (typeof result.session_revision === 'number') persistence.syncRevision?.(result.session_revision);
  options.onWarnings?.(result.warnings ?? []);
  return result.run_id;
}

interface Typing {
  index: number;
  frames: string[];
  intervalMs: number;
  step: number;
}

export function GuidedBrainstormStep(props: GuidedBrainstormStepProps) {
  const services = props.services ?? defaultServices();
  if (props.guidedSession) return <GuidedBrainstormBody {...props} services={services} guidedSession={props.guidedSession} />;
  return <GuidedBrainstormWithSession {...props} services={services} />;
}

function GuidedBrainstormWithSession(props: GuidedBrainstormStepProps & { services: GuidedBrainstormServices }) {
  const guidedSession = useGuidedSession(props.services);
  return <GuidedBrainstormBody {...props} guidedSession={guidedSession} />;
}

function useModelRead<T>(read: (signal: AbortSignal) => Promise<T>, initial: T, locale?: Locale) {
  const pending = useRef<AbortController | null>(null);
  const [attempt, refresh] = useReducer((n: number) => n + 1, 0);
  const [state, setState] = useState<{ value: T; error?: string | null }>({ value: initial });
  const replace = useCallback((value: T) => {
    pending.current?.abort();
    setState({ value, error: null });
  }, []);
  useEffect(() => {
    const request = new AbortController();
    pending.current = request;
    setState(current => current.error === undefined ? current : { value: current.value });
    void read(request.signal).then(value => {
      if (!request.signal.aborted) setState({ value, error: null });
    }, failure => {
      if (!request.signal.aborted) setState(({ value }) => ({ value, error: locale ? localizeGuidedError(failure, locale) : '' }));
    });
    return () => request.abort();
  }, [read, attempt, locale]);
  return { ...state, replace, refresh, attempt };
}

function GuidedBrainstormBody({ locale, lineup, onLaunched, authUnverified = [], api, projectPath, services, guidedSession,
  onBusyChange, formatRetention,
  firstUse, onLastUsedSaved, lineupEditorRequested, onLineupEditorOpened, upgradeSession, upgradeClient,
  labLineup, carriedDraft, hints, onCarryDraft, onLabLineupApplied, defaultsVersion: incomingDefaults, providersVersion: incomingProviders,
  configIsDefault = false, allowReplanLaunch = false, onOpenBudget, sceneTable = null, onSceneModeUpdated, onOpenSceneSettings, launchBlock = null,
  launchResult, active = true, sceneOffer, policySlot, subscriptionOnly, onResetSubscriptionOnly, fallbacks, billingKinds, quotas, onOpenSetup, onOpenProviders,
  onLaunchStateChange,
  launchBlockCode, lineupDraftRef, checkReadiness, suppressPrimary = false,
  workspaceSwitchPending = false }:
  GuidedBrainstormStepProps & { services: GuidedBrainstormServices; guidedSession: GuidedSessionState }) {
  const labels = MESSAGES[locale].guided.brainstorm;
  const m3 = MESSAGES[locale].guided.m3;
  const paste = MESSAGES[locale].guided.pasteRfc;
  const zh = locale === 'zh';
  const session = guidedSession.session;
  const sessionWorkspacePath = guidedSession.workspace?.path ?? session?.workspace_path;
  const revisingParent = hasReplanParent(session);
  const [beforeRfc, afterRfc] = (revisingParent ? paste.editTitle : paste.title).split('RFC');
  const sessionMatches = !!session && guidedSession.canSave !== false
    && (!projectPath || !sessionWorkspacePath || sameWorkspace(projectPath, sessionWorkspacePath));
  const rfcId = useId();
  const hintId = useId();
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const inputEdits = useRef(0);
  const transcriptRef = useRef<HTMLOListElement>(null);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);
  const [messages, setMessages] = useState<BrainstormMessage[]>([]);
  const [respondingModels, setRespondingModels] = useState<(string | null)[]>([]);
  const [input, setInput] = useState('');
  const [scenario, setScenario] = useState<string | null>(null);
  const [turn, setTurn] = useState<BrainstormTurnResult | null>(null);
  // While a reply is typing, the blueprint and options still show the previous turn.
  const [previousTurn, setPreviousTurn] = useState<BrainstormTurnResult | null>(null);
  const [typing, setTyping] = useState<Typing | null>(null);
  const typewriterEnabled = useTypewriterPref();
  const [showRfc, setShowRfc] = useState(false);
  const [confirmRestart, setConfirmRestart] = useState(false);
  const [busyAction, setBusyAction] = useState<'send' | 'launch' | 'reset' | null>(null);
  const [pendingText, setPendingText] = useState<string | null>(null);
  const [failedText, setFailedText] = useState<string | null>(null);
  const [phase, setPhase] = useState<WaitingPhase>('understanding');
  const [error, setError] = useState<string | null>(null);
  const [launchNotReady, setLaunchNotReady] = useState<readonly LaunchNotReadyEntry[]>([]);
  const [retryError, setRetryError] = useState<string | null>(null);
  const [modelChoice, setModelChoice] = useState<string | null>(null);
  const currentVersions = { defaultsVersion: incomingDefaults, providersVersion: incomingProviders, modelLocale: locale };
  const lastModelVersions = useRef({ ...currentVersions, deferRefresh: false });
  // A hidden editor can render once more after saving the reply and just before unmount.
  const deferRefresh = !active && (formatRetention?.retained || busyAction !== null || guidedSession.saving || lastModelVersions.current.deferRefresh);
  const { defaultsVersion, providersVersion, modelLocale } = deferRefresh ? lastModelVersions.current : currentVersions;
  const lastAutoModelRefresh = useRef(Date.now());
  const [profiles, setProfiles] = useState<SavedLineupProfile[]>([]);
  const [selectedLineup, setSelectedLineup] = useState<RecommendedLineup>(lineup);
  const [mode, setMode] = useState<WorkflowMode>('overnight');
  const [preset, setPreset] = useState<string | null>(null);
  const [recommendation, setRecommendation] = useState<WorkflowRecommendation | null>(null);
  const [previousSize, setPreviousSize] = useState<ProjectSize | null>(null);
  const [showSwitch, setShowSwitch] = useState(false);
  const [panelError, setPanelError] = useState<string | null>(null);
  const [revisionPending, setRevisionPending] = useState(false);
  const revisionPrior = useRef('');
  const [launchAttempt, setPendingLaunch] = useState<LaunchPayload | 'recheck' | null>(null);
  const pendingLaunch = launchAttempt === 'recheck' ? null : launchAttempt;
  /** The panel's specialists as the user changed them for this run; kept only while this page stays open. */
  // Undefined allows automatic reuse. Null is the user's choice to use the recommendation.
  const [customPanelists, setCustomPanelists] = useState<PanelSpecialist[] | null>();
  /** Default on: next new blueprint starts from auto-assembled specialists; off reuses the last custom ones. */
  const [panelAutoTeam, setPanelAutoTeam] = useState<boolean>(true);
  const [lastCustomPanelists, setLastCustomPanelists] = useState<PanelSpecialist[] | null>(null);
  // The fast lane: paste or directly edit the RFC markdown, including when revising a stopped run.
  const [entry, setEntry] = useState<'chat' | 'paste'>('chat');
  const [editorVersion, setEditorVersion] = useState(0);
  const [clearedPasteParent, setClearedPasteParent] = useState<string | null>(null);
  const started = messages.length > 0 || pendingText !== null;
  const pasting = entry === 'paste';
  const showPasteEditor = pasting || !started;
  const rfc = useRfcDraft(services, pasting, deferRefresh);
  const [pasted, setPasted] = useState<{ text: string; recommendation: WorkflowRecommendation } | null>(null);
  const [requestedPasteReview, setRequestedPasteReview] = useState<string | null>(null);
  const [recommendError, setRecommendError] = useState<string | null>(null);
  const [recommendAttempt, setRecommendAttempt] = useState(0);
  const [recommendedDefaultsVersion, setRecommendedDefaultsVersion] = useState(defaultsVersion);
  const [leanFlow, setLeanFlow] = useState(true);
  // Off each time the launch step opens; unlike the lean switch it is not kept in the guided session.
  const [pauseAfterPlan, setPauseAfterPlan] = useState(false);
  // Off each time the confirmation opens, never saved to the team or project; only the pending launch keeps it.
  const [repairAllow, setRepairAllow] = useState(false);
  const [repairChanged, setRepairChanged] = useState(false);
  const [confirmationState, setConfirmationState] = useState<{ rfc: string; open: boolean; blockedProviders?: string[] } | null>(null);
  // An upgrade applied in the confirmation card replaces the host's scene table for this visit.
  const [hostScenes, setHostScenes] = useState(sceneTable);
  const [scenes, setScenes] = useState(sceneTable);
  if (hostScenes !== sceneTable) {
    setHostScenes(sceneTable);
    setScenes(refreshLaunchScenes(hostScenes, scenes, sceneTable));
  }
  const [budget, setBudget] = useState<BudgetProfile | 'unavailable' | null>(null);
  const [runLimits, setRunLimits] = useState<RunLimits | null | undefined>(null);
  const launchFlight = useRef(createLaunchFlight());
  const appliedLabTokenRef = useRef<number | null>(null);
  const appliedCarriedDraftTokenRef = useRef<string | null>(null);
  const lastLocalCarry = useRef<string | null>(null);
  const [labLineupApplied, setLabLineupApplied] = useState<{ kept: string[] } | null>(null);
  const initializedSelection = useRef(false);
  const [sessionRestored, setSessionRestored] = useState(false);
  const busy = busyAction !== null;
  const record = session?.workflow.guided_pending_launch;
  const storedLaunch = useMemo(() => savedLaunch(record), [record]);
  // Older chat snapshots can predate their confirmed request. Compare only explicit editor text.
  const checkLaunch = sessionRestored && !busy && !guidedSession.needsLaunchCheck && storedLaunch;
  const draftChanged = checkLaunch && pasting && session?.brainstorm.guided_entry === 'paste'
    && typeof session.brainstorm.guided_pasted_rfc === 'string'
    && comparableRfc(rfc.markdown) !== comparableRfc(checkLaunch.rfc_markdown);
  const launchConflict = guidedSession.sessionConflict ? m3.launch.sessionConflict
    : draftChanged ? m3.launch.draftConflict
    : checkLaunch && !launchAttempt ? m3.launch.requestChanged : null;
  const sessionReady = sessionMatches && !workspaceSwitchPending && !launchConflict;

  const { value: models, error: modelError, refresh: refreshList, attempt: modelsAttempt } = useModelRead<L0ModelsResult>(
    useCallback(signal => services.getL0Models(signal), [services]), { models: [], auto_selected: null }, modelLocale);
  const { value: catalog, replace: setCatalog, error: catalogError, refresh: refreshCatalog, attempt: catalogAttempt } =
    useModelRead<typeof BUILTIN_MODEL_CATALOG>(useCallback(signal => services.getModelCatalog(signal), [services]), BUILTIN_MODEL_CATALOG);
  const modelsLoading = modelError === undefined;
  const catalogLoaded = catalogError !== undefined;
  const retryRound = useMemo(() => Symbol(), [services, modelsAttempt, catalogAttempt, modelLocale]);

  useEffect(() => {
    const previous = lastModelVersions.current;
    lastModelVersions.current = { defaultsVersion, providersVersion, modelLocale, deferRefresh };
    if ((defaultsVersion ?? 0) === (previous.defaultsVersion ?? 0)
      && (providersVersion ?? 0) === (previous.providersVersion ?? 0)) return;
    lastAutoModelRefresh.current = Date.now();
    // The model list already reloads when its error language changes.
    if (previous.modelLocale === modelLocale) refreshList();
    refreshCatalog();
  }, [defaultsVersion, providersVersion, modelLocale, deferRefresh]);

  useEffect(() => {
    if (typeof window === 'undefined' || busy || deferRefresh) return;
    const refreshModels = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      const now = Date.now();
      if (now - lastAutoModelRefresh.current < 60_000) return;
      lastAutoModelRefresh.current = now;
      refreshList();
      refreshCatalog();
    };
    window.addEventListener?.('focus', refreshModels);
    if (typeof document !== 'undefined') document.addEventListener?.('visibilitychange', refreshModels);
    return () => {
      window.removeEventListener?.('focus', refreshModels);
      if (typeof document !== 'undefined') document.removeEventListener?.('visibilitychange', refreshModels);
    };
  }, [busy, deferRefresh]);

  useEffect(() => {
    let active = true;
    void services.getLineupProfiles().then((result) => {
      if (!active) return;
      setProfiles(result.profiles);
      const autoTeam = result.last_used?.panel_auto_team !== false;
      const saved = result.last_used?.panelists?.length ? result.last_used.panelists : null;
      setPanelAutoTeam(autoTeam);
      setLastCustomPanelists(saved);
    }).catch(() => {});
    return () => { active = false; };
  }, [services, defaultsVersion]);

  // The server is authoritative; the legacy per-project copy is only a migration fallback.
  useEffect(() => {
    if (!session || !sessionReady || sessionRestored) return;
    setSessionRestored(true);
    const draft = session.brainstorm;
    const lastCarryToken = draft.guided_carried_draft_token;
    appliedCarriedDraftTokenRef.current = typeof lastCarryToken === 'string' ? lastCarryToken : null;
    const snapshot = savedTurn(draft.guided_turn_snapshot);
    const legacy = projectPath ? loadBrainstorm(browserStorage(), projectPath) : null;
    const matchingSnapshot = snapshot?.rfc_markdown === draft.latest_rfc_draft ? snapshot : null;
    const matchingLegacy = legacy?.turn?.rfc_markdown === draft.latest_rfc_draft ? legacy.turn : null;
    const restored = matchingSnapshot ?? matchingLegacy ?? turnFromSession(session);
    setMessages(draft.messages);
    setTurn(restored);
    setScenario(typeof draft.guided_scenario === 'string' ? draft.guided_scenario : legacy?.scenario ?? null);
    setInput(typeof draft.guided_input === 'string' ? draft.guided_input : '');
    setModelChoice(draft.selected_l0_model);
    setRespondingModels(Array.isArray(draft.guided_responding_models)
      ? draft.guided_responding_models.map((value: unknown) => typeof value === 'string' ? value : null) : []);
    setRetryError(typeof draft.guided_retry_error === 'string' ? draft.guided_retry_error : null);
    const revision = savedRevision(draft);
    const needsRevision = !!session.active_run_id && draft.guided_draft_parent_run_id !== session.active_run_id;
    revisionPrior.current = needsRevision && revision?.run_id === session.active_run_id && revision.prior_rfc
      ? revision.prior_rfc : needsRevision ? draft.latest_rfc_draft : '';
    setRevisionPending(needsRevision && !!revisionPrior.current.trim());
    if (storedLaunch) setPendingLaunch(storedLaunch);
    const savedPasted = typeof draft.guided_pasted_rfc === 'string' ? draft.guided_pasted_rfc : null;
    const initialPasted = savedPasted !== null && (draft.guided_entry === 'paste' || savedPasted.trim())
      ? savedPasted : (needsRevision ? revisionPrior.current : draft.latest_rfc_draft);
    if (initialPasted) rfc.edit(initialPasted);
    const restoreAsPaste = draft.guided_entry === 'paste'
      || (needsRevision && !draft.has_online_draft && !matchingSnapshot && draft.messages.length === 0
        && !revision?.requested_changes && !!initialPasted.trim());
    if (restoreAsPaste) setEntry('paste');
    setLeanFlow(session.workflow.guided_lean_flow !== false);
    if (restored?.recommendation) {
      const previous = initialWorkflow(restored.recommendation, session, lineup);
      const inherited = allowReplanLaunch && hasReplanParent(session);
      setRecommendation(restored.recommendation);
      setPreviousSize(previous.previousSize);
      setShowSwitch(!inherited && previous.showSwitch);
      const stored = session.workflow.lineup;
      setSelectedLineup(Object.keys(stored.roles).length
        ? withWorkflowLineup(lineup, stored, inherited || !!restored.recommendation.lineup)
        : previous.lineup);
      setMode(!inherited && panelFailureCode(restored.recommendation) && session.workflow.mode === 'panel'
        ? 'overnight' : session.workflow.mode ?? previous.mode);
      setPreset(session.workflow.preset ?? restored.recommendation.preset);
      const code = panelFailureCode(restored.recommendation);
      if (code) setPanelError(m3.recommendation.reasons[code as keyof typeof m3.recommendation.reasons]);
      initializedSelection.current = !needsRevision;
    } else if (restoreAsPaste && Object.keys(session.workflow.lineup.roles).length) {
      // A pasted draft keeps its team and mode; its recommendation is fetched again and decides readiness.
      const stored = session.workflow.lineup;
      const inherited = allowReplanLaunch && hasReplanParent(session);
      setSelectedLineup(withWorkflowLineup(lineup, stored, inherited));
      setMode(session.workflow.mode ?? 'overnight');
      setPreset(session.workflow.preset);
      initializedSelection.current = !needsRevision;
    }
    // Settings may have changed while the page was closed.
    if (initializedSelection.current && !editedHere(session.workflow.lineup)) setRecommendedDefaultsVersion(undefined);
  }, [session, sessionReady, sessionRestored, projectPath, lineup, m3, storedLaunch]);

  useEffect(() => {
    if (!sessionReady || !sessionRestored || !carriedDraft || appliedCarriedDraftTokenRef.current === carriedDraft.token) return;
    // The host token is the identity of the handoff, even when successive drafts have identical text.
    const { composer } = mergeDraftIntoComposer({ composer: input, draft: carriedDraft.text, carriedDraft: null });
    if (composer === input) return;
    appliedCarriedDraftTokenRef.current = carriedDraft.token;
    setInput(composer);
    guidedSession.save({ brainstorm: { guided_input: composer, guided_carried_draft_token: carriedDraft.token } });
  }, [carriedDraft, guidedSession.save, input, sessionReady, sessionRestored]);

  const receiveCarryIn = useEffectEvent((draft: string) => {
    const { composer } = mergeDraftIntoComposer({ composer: input, draft, carriedDraft: null });
    // Render at once: the next carry must build on this text.
    flushSync(() => setInput(composer));
    guidedSession.save({ brainstorm: { guided_input: composer } });
  });
  // Only a failed preparation can recover a new pending record in this already open editor.
  useEffect(() => {
    if (launchAttempt === 'recheck' && sessionReady) setPendingLaunch(storedLaunch);
  }, [launchAttempt, sessionReady, storedLaunch]);

  const inputDisabled = busyAction === 'reset' || !!launchAttempt || !sessionReady;
  const controlsDisabled = busy || inputDisabled;
  const sendDisabled = controlsDisabled || modelsLoading;
  const carryInWorkspace = active && !inputDisabled && sessionRestored ? guidedSession.workspace : undefined;
  useEffect(() => carryInWorkspace && subscribeBlueprintCarryIn(carryInWorkspace, receiveCarryIn), [carryInWorkspace]);

  // An empty saved paste is also an edit. Older sessions can lack this field entirely.
  const hasSavedPaste = (session?.brainstorm.guided_entry === 'paste' && typeof session.brainstorm.guided_pasted_rfc === 'string')
    || (clearedPasteParent !== null && clearedPasteParent === session?.active_run_id);
  // Recover the stopped parent run's RFC snapshot if an older session entered replan without a saved draft.
  useEffect(() => {
    if (!sessionReady || hasSavedPaste || !session?.active_run_id || !hasReplanParent(session)) return undefined;
    if (session.brainstorm.guided_draft_parent_run_id === session.active_run_id) return undefined; // includes Start Over
    if (session.brainstorm.latest_rfc_draft.trim() || rfc.markdown.trim() || typeof services.getRunRfc !== 'function') return undefined;
    let active = true;
    const parentId = session.active_run_id;
    void services.getRunRfc(parentId).then((res) => {
      const recovered = res.rfc && !res.rfc.truncated ? res.rfc.text : '';
      if (!active || !recovered.trim()) return;
      revisionPrior.current = recovered;
      setRevisionPending(true);
      rfc.edit(recovered);
      if (messages.length === 0) setEntry('paste');
      guidedSession.save({ brainstorm: { latest_rfc_draft: recovered, guided_pasted_rfc: recovered } });
      void guidedSession.flush().catch(() => {});
    }).catch(() => {});
    return () => { active = false; };
  }, [sessionReady, hasSavedPaste, session?.active_run_id, session?.brainstorm.latest_rfc_draft, session?.brainstorm.guided_draft_parent_run_id,
    rfc.markdown, messages.length, services]);

  useEffect(() => {
    if (!typing) return undefined;
    if (!typewriterEnabled || typing.step >= typing.frames.length - 1) {
      setTyping(null);
      return undefined;
    }
    const timer = setTimeout(() => setTyping((current) => current && { ...current, step: current.step + 1 }), typing.intervalMs);
    return () => clearTimeout(timer);
  }, [typing, typewriterEnabled]);

  useEffect(() => {
    if (busyAction !== 'send') {
      setPhase('understanding');
      return undefined;
    }
    setPhase('understanding');
    const draftingTimer = setTimeout(() => setPhase('drafting'), 5_000);
    const slowTimer = setTimeout(() => setPhase('slow'), 45_000);
    return () => {
      clearTimeout(draftingTimer);
      clearTimeout(slowTimer);
    };
  }, [busyAction]);

  useEffect(() => {
    const list = transcriptRef.current;
    if (list) list.scrollTop = list.scrollHeight;
  }, [messages.length, typing?.step, pendingText]);

  const shownTurn = typing ? previousTurn : turn;
  const checklist = normalizeChecklist(shownTurn).map((item) => revisionPending ? { ...item, status: 'clear' as const } : item);
  const progress = checklistProgress(checklist);
  const assumptions = checklist.filter((item) => item.status === 'assumed');
  const card = shownTurn?.blueprint ?? null;
  const replanLaunchBlocked = hasReplanParent(session) && !allowReplanLaunch && !pendingLaunch;
  // A revision keeps its parent's workflow, team and flow setting.
  const revisionLaunch = allowReplanLaunch && hasReplanParent(session);
  const pastedCurrent = !!pasted && pasted.text === rfc.markdown;
  // Preparing a launch scans provider CLIs. For an incomplete draft, wait until the user requests it.
  const needsPasteReview = pasting && rfc.readiness?.safe_for_overnight === false
    && !pastedCurrent && !pendingLaunch && requestedPasteReview !== rfc.markdown;
  const activeRecommendation = pasting ? pasted?.recommendation ?? null : recommendation;
  const shownRecommendation = (pasting ? !!pasted && !!rfc.markdown.trim() && !needsPasteReview : canLaunch(card) && !revisionPending)
    ? activeRecommendation : null;
  const showLaunchCard = shownRecommendation !== null;
  const composerPrimary = active && !suppressPrimary && !shownRecommendation && !confirmRestart;
  const readyProviders = useMemo(() => [...new Set(models.models.map((model) => model.provider))], [models]);
  const restorablePanelists = applySavedPanelists(lastCustomPanelists, shownRecommendation?.panelists, readyProviders, catalog);
  const panelistsForRun = customPanelists === undefined && !panelAutoTeam ? restorablePanelists : customPanelists;
  useEffect(() => {
    if (!lineupDraftRef) return;
    lineupDraftRef.current = {
      roles: selectedLineup.roles, model_overrides: selectedLineup.model_overrides ?? {},
      ...(panelistsForRun?.length ? { panelists: panelistsForRun } : {}),
    };
    return () => { lineupDraftRef.current = null; };
  }, [lineupDraftRef, selectedLineup, panelistsForRun]);

  const chosen: WorkflowLineup = {
    roles: { ...selectedLineup.roles }, model_overrides: { ...(selectedLineup.model_overrides ?? {}) },
    ...(activeRecommendation?.size ? { size: activeRecommendation.size } : {}),
    ...(selectedLineup.customized !== undefined ? { customized: selectedLineup.customized } : {}),
    ...(selectedLineup.budget ? { budget: selectedLineup.budget } : {}),
  };
  // The launch sends exactly this request (or the saved pending one), and the card and its confirmation show it.
  const markdown = pendingLaunch?.rfc_markdown ?? (pasting ? rfc.markdown : turn?.rfc_markdown ?? '');
  const reviewedRfc = confirmationState?.rfc === markdown;
  // 当前草稿持有确认状态，离开页面只关闭确认区。
  useEffect(() => {
    if (!active || launchConflict) {
      closeConfirmation();
      setConfirmRestart(false);
    }
  }, [active, launchConflict]);
  const confirming = active && reviewedRfc && confirmationState.open;
  const readProjectDefaults = showLaunchCard || showPasteEditor;
  useEffect(() => {
    if (!readProjectDefaults) return;
    let current = true;
    setBudget(null);
    setRunLimits(null);
    void services.getRolesConfig().then(
      (config) => {
        if (!current) return;
        setBudget(config.budget_profile);
        setRunLimits(config.limits);
      },
      () => {
        if (!current) return;
        setBudget('unavailable');
        setRunLimits(null);
      },
    );
    return () => { current = false; };
  }, [readProjectDefaults, defaultsVersion, services]);

  useEffect(() => {
    if (!labLineup || !sessionReady || modelsLoading || !catalogLoaded || appliedLabTokenRef.current === labLineup.token) return;
    appliedLabTokenRef.current = labLineup.token;
    initializedSelection.current = true;
    const providers = readyProviders.length > 0 ? readyProviders : Object.values(lineup.roles);
    const { lineup: nextLineup, kept } = applyLabLineup(selectedLineup, labLineup, providers, catalog);
    const nextMode = revisionLaunch ? session!.workflow.mode ?? mode
      : labLineup.mode === 'panel' && panelFailureCode(activeRecommendation) ? mode : labLineup.mode;
    setSelectedLineup(nextLineup);
    setMode(nextMode);
    saveWorkflow(nextLineup, nextMode, preset);
    setLabLineupApplied({ kept });
    onLabLineupApplied?.(kept);
  }, [labLineup, sessionReady, modelsLoading, catalogLoaded, readyProviders, lineup, selectedLineup, catalog,
    activeRecommendation, mode, preset, onLabLineupApplied]);

  const { bindings, changeRow } = useBindingDraft(reviewedRfc && !pendingLaunch ? markdown : null, services);
  const request = pendingLaunch ?? launchRequest(markdown, chosen, mode, preset,
    leanFlow, activeRecommendation, panelistsForRun, bindings, revisionLaunch ? null : scenes,
    !revisionLaunch && pauseAfterPlan);
  const refused = confirming ? confirmationState.blockedProviders : undefined;
  const selectedLock = subscriptionOnly ?? (refused ? true : undefined);
  const lock = revisionLaunch ? undefined : pendingLaunch ? pendingLaunch.subscription_only : selectedLock;
  const { specialists, synthesizer } = useLaunchPanel(request.panelists, shownRecommendation);
  const policyRoles: Record<string, string | { provider: string; model: string }> = { ...request.lineup.roles };
  if (request.mode === 'panel') {
    specialists.forEach((member, index) => {
      const label = m3.recommendation.panelPerspectives[member.perspective] ?? member.perspective;
      policyRoles[`${index + 1} · ${label}`] = member;
    });
    if (synthesizer) policyRoles[translateRole('synthesizer', locale)] = synthesizer;
  }
  const localSummary = summarizeLaunchPolicy({ ...request.lineup, roles: policyRoles, fallbacks, billingKinds }, lock === true);
  const summary = refused && lock ? { ...localSummary, blocked: true, meteredProviders: refused } : localSummary;
  const policyBlocked = !pendingLaunch && summary.blocked;
  const confirmationResult: LaunchShellProps['launchResult'] = confirming && policyBlocked ? {
    state: 'blocked', pendingCount: (launchResult?.pendingCount ?? 0) + 1,
    items: [...(launchResult?.items ?? []), { code: 'launch_blocked', message: m3.launchPolicy.blockedTitle }],
  } : launchResult;
  const flow = revisionLaunch ? 'inherited' : requestFlow(request, activeRecommendation);
  // A saved tagged lineup can also become stale while the blueprint is unmounted.
  const budgetChanged = selectedLineup.ready && !editedHere(selectedLineup) && selectedLineup.budget
    && budget && budget !== 'unavailable' && selectedLineup.budget !== budget;
  const refreshNeeded = !revisionLaunch && !pendingLaunch && (defaultsVersion !== recommendedDefaultsVersion || budgetChanged);
  const pastedRfc = pasting && rfc.readiness && !needsPasteReview ? rfc.markdown : null;
  const chatRfc = !pasting && !revisionPending && recommendation && turn?.rfc_markdown.trim() ? turn.rfc_markdown : null;
  const refreshFor = refreshNeeded ? pastedRfc ?? chatRfc : null;
  const refreshSize = refreshFor && !pasting ? turn?.guide?.size : null;
  // First use waits for an accepted recommendation or a hand-edited team; a pending replay is never gated.
  const firstUseBlocked = (firstUse === 'loading' || firstUse === 'first') && selectedLineup.customized !== true && !pendingLaunch;
  const effectiveProvidersKey = Object.values(selectedLineup.roles).join('\0');
  const customizedLineup = selectedLineup.customized === true;
  const hasPendingLaunch = !!pendingLaunch;
  useEffect(() => {
    if (!onLaunchStateChange) return;
    onLaunchStateChange({
      providers: effectiveProvidersKey ? effectiveProvidersKey.split('\0') : [],
      customized: customizedLineup,
      hasPendingLaunch,
    });
    return () => { onLaunchStateChange(null); };
  }, [onLaunchStateChange, effectiveProvidersKey, customizedLineup, hasPendingLaunch]);
  const launchable = (pasting
    ? !!rfc.markdown.trim() && !!rfc.readiness && pastedCurrent && !replanLaunchBlocked
    : canLaunch(card) && !!recommendation && !typing && !revisionPending && !retryError && !replanLaunchBlocked)
    && selectedLineup.ready && !busy && sessionReady && flow !== null && !launchBlock
    && (!refreshFor || editedHere(selectedLineup))
    && !firstUseBlocked
    && !(request.panelists && panelistsShareOneModel(request.panelists));
  const canConfirm = sessionReady && launchAttempt !== 'recheck' && (launchable || !!pendingLaunch);
  // Refresh older chat recommendations so the launch card can show the actual flow.
  const recommendFor = refreshFor ?? (pasting ? pastedRfc
    : !revisionLaunch && recommendation && isStaleRecommendation(recommendation) ? chatRfc : null);
  const recommending = !recommendError && (refreshFor !== null
    || (pasting ? pastedRfc !== null && !pastedCurrent : recommendFor !== null));
  const skip = pasting && rfc.readiness ? decideRfcSkip(rfc.readiness) : null;
  const savedRows = pendingLaunch?.criterion_bindings ?? [];
  const confirmationBindings: LaunchBindings = pendingLaunch
    ? { status: 'ready', rows: savedRows, commands: [...new Set(savedRows.flatMap((row) => row.gate_commands))] }
    : bindings;
  const budgetLabel = budget === null ? m3.launch.budgetLoading : budget === 'unavailable' ? m3.launch.budgetUnavailable
      : MESSAGES[locale].budgetProfile.options[budget].label;
  const limitsLabel: string | undefined = budget === null
    ? m3.launch.budgetLoading
    : budget === 'unavailable' || runLimits === null
      ? MESSAGES[locale].guided.limits.unavailable
      : runLimits === undefined
        ? undefined
        : formatRunLimitsSummary(runLimits, locale);
  const providerBlock = ['no_team', 'tools_unavailable'].includes(launchBlockCode ?? launchBlock ?? '');
  const openBlock = providerBlock ? onOpenProviders : onOpenSetup;
  const repairInput = confirming && !revisionLaunch && !pendingLaunch && api?.previewRepair
    ? { workspace: guidedSession.workspace ?? null, lineup: request.lineup, scenes: request.scenes, allow: repairAllow } : null;
  // A catalog sync can change what the server would approve, so it asks again.
  const repair = useRepairPreview(api?.previewRepair, repairInput, catalog);
  const repairFields = repairInput ? repairLaunchFields(repair.state, repair.key, repairAllow) : {};
  const repairBlocked = repairFields === null;
  const savedRepair = pendingLaunch && (pendingLaunch.repair_snapshot || pendingLaunch.allow_repair_effort_step_up !== undefined)
    ? pendingLaunch : null;
  const repairView: RepairPreviewView | null = !confirming ? null : savedRepair ? {
    allow: savedRepair.allow_repair_effort_step_up === true, status: 'saved', changed: false,
    rows: savedRepair.repair_snapshot ? repairSlotRows(savedRepair.repair_snapshot, catalog, locale) : [],
  } : repairInput ? {
    allow: repairAllow, changed: repairChanged,
    status: repair.state.status === 'ready' ? 'ready' : repair.state.status === 'failed' ? 'failed' : 'loading',
    rows: 'snapshot' in repair.state && repair.state.snapshot ? repairSlotRows(repair.state.snapshot, catalog, locale) : [],
    onAllowChange: (next) => { setRepairAllow(next); setRepairChanged(false); },
    onRetry: repair.retry,
  } : null;
  const readStart = confirming && !revisionLaunch ? api?.getLaunchBase : undefined;
  const [launchStart, setLaunchStart] = useState<LaunchStart>('loading');
  useEffect(() => {
    if (!readStart) {
      setLaunchStart('loading');
      return;
    }
    let active = true;
    // Asked again while the card is open, as after a new fallback order, the last answer stays: its lines would come and go.
    readStart().then((base) => { if (active) setLaunchStart(base); }, () => { if (active) setLaunchStart('failed'); });
    return () => { active = false; };
  }, [readStart]);
  const confirmation = confirming ? {
    start: revisionLaunch ? 'revision' as const : readStart ? launchStart : undefined,
    ...launchConfirmation(request, catalog, activeRecommendation, {
      locale, copy: m3, inherited: revisionLaunch,
      bindings: confirmationBindings,
      budget: budgetLabel,
      limits: limitsLabel,
      missingSections: skip?.kind === 'confirm'
        ? skip.missingSections.map((section) => translateRfcSection(section, locale, MESSAGES[locale].wizard)) : [],
    }),
    error: !busy ? error : null,
  } : null;

  const receiveRecommendation = useEffectEvent((text: string, next: WorkflowRecommendation, refresh: boolean) => {
    if (pasting) {
      // A reopened pasted draft has a saved team before it has a fresh recommendation.
      adoptPasted(text, next, refresh || (next.lineup?.budget !== undefined && next.lineup.budget !== selectedLineup.budget));
    } else if (refresh) {
      setRecommendation(next);
      adoptRecommendation(next, true);
    } else {
      setRecommendation((current) => refreshedRecommendation(current, next));
      // A restored blueprint can learn here that its panel is unavailable.
      if (next.panel_blocked && PANEL_FAILURE_CODES.has(next.panel_blocked)) {
        setPanelError(m3.recommendation.reasons[next.panel_blocked as keyof typeof m3.recommendation.reasons]);
        setMode((current) => (current === 'panel' ? 'overnight' : current));
      }
    }
  });

  // Hiding pauses delivery. Only a new draft, retry or recommendation context needs another request.
  const requestRecommendation = useMemo(() => {
    if (!sessionReady || recommendFor === null || (!refreshFor && pasting && pastedCurrent)) return null;
    let request: ReturnType<typeof services.recommendBlueprint> | undefined;
    return () => request ??= services.recommendBlueprint(recommendFor, refreshSize, initializedSelection.current);
  }, [recommendFor, pasting, pastedCurrent, recommendAttempt, refreshFor, refreshSize, defaultsVersion, sessionReady, services]);
  useEffect(() => {
    if (deferRefresh || !requestRecommendation || recommendFor === null) return;
    let active = true;
    setRecommendError(null);
    void requestRecommendation().then(({ recommendation: next }) => {
      if (!active) return;
      receiveRecommendation(recommendFor, next, refreshFor !== null);
      if (refreshFor !== null) setRecommendedDefaultsVersion(defaultsVersion);
    }, (failure: unknown) => { if (active) setRecommendError(localizeGuidedError(failure, locale)); });
    return () => { active = false; };
  }, [requestRecommendation, deferRefresh, recommendFor, refreshFor, defaultsVersion]);

  const lastIndex = messages.length - 1;
  const question = !typing && !busy && messages[lastIndex]?.role === 'assistant' ? turn?.guide?.question ?? '' : '';
  const hint = notReadyReason(shownTurn, selectedLineup.ready, labels, zh ? '、' : ', ');

  function persist(next: SavedBrainstorm) {
    if (projectPath) saveBrainstorm(browserStorage(), projectPath, next);
  }

  function showResult(result: { messages: BrainstormMessage[]; turn: BrainstormTurnResult }) {
    const selected = selectBrainstormResult(turn, result.turn);
    const nextModels = result.messages.map((message, index) =>
      index === result.messages.length - 1 && message.role === 'assistant'
        ? result.turn.responding_model ?? null : respondingModels[index] ?? null);
    setPreviousTurn(turn);
    setMessages(result.messages);
    setRespondingModels(nextModels);
    setTurn(selected.turn);
    setRetryError(selected.retryError);
    persist({ messages: result.messages, scenario, turn: selected.turn });
    if (session) {
      // The chat endpoint already persisted the authoritative transcript and draft.
      // Edits are already queued. Only persist the automatic clear after sending the input.
      if (typeof selected.turn.session_revision === 'number') guidedSession.syncRevision?.(selected.turn.session_revision);
      const clearedInput = session.brainstorm.guided_input && inputRef.current?.value === '';
      guidedSession.save({ brainstorm: {
        selected_l0_model: modelChoice,
        guided_turn_snapshot: JSON.stringify(selected.turn),
        guided_responding_models: nextModels,
        guided_scenario: scenario,
        ...(clearedInput ? { guided_input: '' } : {}),
        guided_retry_error: selected.retryError,
        ...(!selected.retryError ? {
          guided_draft_parent_run_id: session.active_run_id,
          ...(session.active_run_id && selected.turn.rfc_markdown.trim()
            ? { guided_pasted_rfc: selected.turn.rfc_markdown } : {}),
        } : {}),
      } });
      void guidedSession.flush().catch(() => {});
    }
    if (!selected.retryError) {
      setRevisionPending(false);
      revisionPrior.current = '';
      if (session?.active_run_id && selected.turn.rfc_markdown.trim()) {
        setClearedPasteParent(null);
        rfc.edit(selected.turn.rfc_markdown);
      }
      if (result.turn.recommendation) {
        setRecommendation(result.turn.recommendation);
        adoptRecommendation(result.turn.recommendation);
      }
    }
    if (selected.retryError || !isTypewriterOn() || deviceReducesMotion()) { setTyping(null); return; }
    const { frames, intervalMs } = typewriterFrames(result.turn.reply);
    setTyping(frames.length > 1 ? { index: result.messages.length - 1, frames, intervalMs, step: 0 } : null);
  }

  /** The first recommendation sets the team and mode; defaults refreshes update automatic teams. */
  function adoptRecommendation(next: WorkflowRecommendation, refreshAutomatic = false) {
    const code = panelFailureCode(next);
    setPanelError(code ? m3.recommendation.reasons[code as keyof typeof m3.recommendation.reasons] : null);
    if (appliedLabTokenRef.current !== null) {
      // A recommendation determines readiness even when the user already supplied the team.
      setSelectedLineup((current) => ({ ...current, ready: !!next.lineup }));
    }
    if (!initializedSelection.current) {
      const initial = initialWorkflow(next, session, lineup);
      const inherited = revisionLaunch && session ? withWorkflowLineup(lineup, session.workflow.lineup, true) : null;
      setSelectedLineup(inherited ?? initial.lineup);
      setMode(inherited ? session!.workflow.mode ?? 'overnight' : initial.mode);
      const initialPreset = inherited ? session!.workflow.preset : session?.active_run_id && session.workflow.mode === initial.mode
        ? session.workflow.preset : next.preset;
      setPreset(initialPreset);
      setPreviousSize(initial.previousSize);
      setShowSwitch(!inherited && initial.showSwitch);
      initializedSelection.current = true;
      setRecommendedDefaultsVersion(defaultsVersion);
      if (!inherited) saveWorkflow(initial.lineup, initial.mode, initialPreset, next.size ?? undefined);
    } else {
      const panelUnavailable = !!code && mode === 'panel' && !revisionLaunch;
      const refreshTeam = refreshAutomatic && !editedHere(selectedLineup);
      const nextLineup = refreshTeam
        ? next.lineup ? withWorkflowLineup(lineup, next.lineup, true) : { ...selectedLineup, ready: false }
        : selectedLineup;
      if (refreshTeam) setSelectedLineup(nextLineup);
      if (panelUnavailable) {
        setMode('overnight');
        setPreset(next.preset);
      }
      if (panelUnavailable || (refreshTeam && next.lineup)) {
        saveWorkflow(nextLineup, panelUnavailable ? 'overnight' : mode, panelUnavailable ? next.preset : preset,
          refreshTeam ? next.size ?? undefined : undefined);
      }
    }
    if (previousSize && next.size_changed === true && !(allowReplanLaunch && hasReplanParent(session))) setShowSwitch(true);
  }

  /** A pasted RFC's recommendation also decides whether its team is ready, every time the text changes. */
  function adoptPasted(text: string, next: WorkflowRecommendation, refreshAutomatic = false) {
    setPasted({ text, recommendation: next });
    adoptRecommendation(next, refreshAutomatic);
    setSelectedLineup((current) => ({ ...current, ready: revisionLaunch || !!next.lineup }));
  }

  function editPasted(text: string) {
    rfc.edit(text);
    setRequestedPasteReview(null);
    setRecommendError(null);
    setEntry('paste');
    if (sessionReady) guidedSession.save({ brainstorm: { guided_entry: 'paste', guided_pasted_rfc: text } });
  }

  function carryDraftToChat(draft: string) {
    if (onCarryDraft) {
      onCarryDraft(draft);
    } else {
      const merged = mergeDraftIntoComposer({ composer: input, draft, carriedDraft: lastLocalCarry.current });
      lastLocalCarry.current = merged.carriedDraft;
      if (merged.composer !== input) {
        setInput(merged.composer);
        guidedSession.save({ brainstorm: { guided_input: merged.composer } });
      }
    }
    changeEntry('chat');
  }

  function changeEntry(next: 'chat' | 'paste') {
    setEntry(next);
    closeConfirmation();
    setRecommendError(null);
    const hasText = !!rfc.markdown.trim();
    if (next === 'paste') {
      const current = hasText || hasSavedPaste ? rfc.markdown
        : turn?.rfc_markdown || revisionPrior.current || session?.brainstorm.latest_rfc_draft || '';
      if (current !== rfc.markdown && current.trim()) rfc.edit(current);
      if (sessionReady) openRfcEditor(guidedSession.save, session.brainstorm, current);
      return;
    }
    setRequestedPasteReview(null);
    setClearedPasteParent(revisingParent && hasSavedPaste && !hasText ? session?.active_run_id ?? null : null);
    if (revisingParent && hasText) revisionPrior.current = rfc.markdown;
    if (sessionReady) guidedSession.save({ brainstorm: {
      guided_entry: next, ...(revisingParent && hasText ? { latest_rfc_draft: rfc.markdown } : {}),
    } });
  }

  function changeLeanFlow(next: boolean) {
    setLeanFlow(next);
    if (session) {
      guidedSession.save({ workflow: { guided_lean_flow: next ? null : false } });
      void guidedSession.flush().catch(() => {});
    }
  }

  function openConfirmation() {
    if (!canConfirm) return;
    setRepairAllow(false);
    setRepairChanged(false);
    setConfirmationState({ rfc: markdown, open: true });
  }

  function closeConfirmation() {
    setConfirmationState((current) => current && { ...current, open: false });
  }

  function workflowUpdate(nextLineup: RecommendedLineup, nextMode: WorkflowMode, nextPreset: string | null, size?: ProjectSize) {
    const current = session!.workflow.lineup;
    return {
      mode: nextMode, preset: nextPreset, panel_enabled: nextMode === 'panel',
      lineup: {
        roles: replacementMap(current.roles, nextLineup.roles),
        model_overrides: replacementMap(current.model_overrides, nextLineup.model_overrides ?? {}),
        ...(size ? { size } : {}),
        ...(nextLineup.customized !== undefined || current.customized === true
          ? { customized: nextLineup.customized === true } : {}),
        ...(nextLineup.remembered !== current.remembered ? { remembered: nextLineup.remembered ?? null } : {}),
        ...(nextLineup.budget ? { budget: nextLineup.budget } : {}),
      },
    };
  }

  function saveWorkflow(nextLineup: RecommendedLineup, nextMode: WorkflowMode, nextPreset: string | null, size?: ProjectSize) {
    if (!session) return;
    guidedSession.save({ workflow: workflowUpdate(nextLineup, nextMode, nextPreset, size) });
    void guidedSession.flush().catch(() => {});
  }

  function changeLineup(next: RecommendedLineup) {
    // A hand-edited team is kept by every later recommendation; it is saved on launch.
    const custom = { ...next, customized: true, remembered: false };
    setLaunchNotReady([]);
    setSelectedLineup(custom);
  }

  /** Replace this run's team, specialists and scenes after upgrades were applied on the confirmation card. */
  function applyUpgrades(selection: UpgradedSelection) {
    if (revisionLaunch || pendingLaunch) return;
    if (selection.lineup) {
      const nextLineup: RecommendedLineup = {
        ...selectedLineup,
        roles: { ...selection.lineup.roles },
        model_overrides: { ...selection.lineup.model_overrides },
        ...(selection.lineup.budget ? { budget: selection.lineup.budget } : {}),
        remembered: false,
      };
      setSelectedLineup(nextLineup);
    }
    if (selection.panelists) setCustomPanelists(selection.panelists);
    if (selection.scenes !== undefined) setScenes(selection.scenes);
  }

  function changeMode(next: WorkflowMode) {
    if (next === 'panel' && panelError) return;
    setLaunchNotReady([]);
    setMode(next);
    const nextPreset = next === recommendation?.mode ? recommendation.preset : null;
    setPreset(nextPreset);
  }

  // The model picker is memoized: its props must keep their identity while a draft is typed.
  const { save: saveSession, flush: flushSession } = guidedSession;
  const hasSession = !!session;
  const changeModel = useCallback((next: string | null) => {
    if (controlsDisabled) return;
    setModelChoice(next);
    if (hasSession) {
      saveSession({ brainstorm: { selected_l0_model: next } });
      void flushSession().catch(() => {});
    }
  }, [controlsDisabled, hasSession, saveSession, flushSession]);
  const retryModels = useCallback(() => {
    if (modelError !== null) refreshList();
    if (catalogError !== null) refreshCatalog();
  }, [modelError, catalogError, refreshList, refreshCatalog]);
  // The picker's clock moves only when the set of cooling channels changes.
  const nowSec = Math.floor(Date.now() / 1000);
  const cooling = [...cooldownProviderSet(quotas, nowSec)].join('\0');
  const quotaNowSec = useMemo(() => nowSec, [quotas, cooling]);

  function requestContext(text: string) {
    return brainstormRequestContext(session, revisionPrior.current, text, modelChoice, models.auto_selected);
  }

  async function run(mode: 'send' | 'reset', action: () => Promise<void>): Promise<boolean> {
    onBusyChange?.(true);
    setBusyAction(mode);
    setError(null);
    try {
      await action();
      return true;
    } catch (err) {
      if (!mountedRef.current) return false;
      const code = err instanceof ApiError && err.code;
      setError(code === 'WORKSPACE_CHANGED' ? m3.brainstorm.workspaceChanged
        : code === 'BRAINSTORM_SESSION_CHANGED' ? m3.brainstorm.stale : localizeGuidedError(err, locale));
      return false;
    } finally {
      if (mountedRef.current) {
        setBusyAction(null);
        onBusyChange?.(false);
      }
    }
  }

  async function sendText(text: string) {
    if (!text || sendDisabled) return;
    setTyping(null);
    // A retry or suggested answer may send something other than the current draft.
    const edits = inputEdits.current;
    if (input.trim() === text) setInput('');
    setFailedText(null);
    setPendingText(text);
    const ok = await run('send', async () => {
      await guidedSession.flush();
      if (!mountedRef.current) return;
      const result = await sendBrainstormTurn(api ?? defaultApi(), messages, text, scenario, locale, undefined, requestContext(text));
      if (!mountedRef.current) return;
      showResult(result);
    });
    if (!mountedRef.current) return;
    setPendingText(null);
    if (!ok) {
      // Clearing the box while waiting is an edit too.
      if (edits === inputEdits.current) setInput((current) => current || input || text);
      setFailedText(text);
    }
  }

  function retry() {
    if (sendDisabled) return;
    if (failedText) {
      void sendText(failedText);
      return;
    }
    setTyping(null);
    void run('send', async () => {
      await guidedSession.flush();
      if (!mountedRef.current) return;
      const text = retryTranscript(messages)?.at(-1)?.content ?? '';
      const result = await retryBrainstormTurn(api ?? defaultApi(), messages, scenario, locale, undefined, requestContext(text));
      if (!mountedRef.current) return;
      showResult(result);
    });
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void sendText(input.trim());
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (shouldSubmitOnKey({
      key: event.key,
      shiftKey: event.shiftKey,
      isComposing: event.nativeEvent.isComposing,
      keyCode: event.keyCode,
    })) {
      event.preventDefault();
      void sendText(input.trim());
    }
  }

  function pickExample(item: BrainstormScenario) {
    if (inputDisabled) return;
    const example = zh ? item.prompt_zh : item.prompt_en;
    const next = applyExample(input, example);
    // Only an example that actually lands in the box sets the scenario.
    if (next === example) {
      setScenario(item.id);
      setInput(next);
      guidedSession.save({ brainstorm: { guided_scenario: item.id, guided_input: next } });
    }
    inputRef.current?.focus();
  }

  function editItem(id: ChecklistId) {
    if (controlsDisabled) return;
    const next = editPrefill(input, labels.editPrefill(labels.items[id]), EDIT_PREFIXES);
    setInput(next);
    guidedSession.save({ brainstorm: { guided_input: next } });
    const box = inputRef.current;
    if (box) {
      box.focus();
      requestAnimationFrame(() => box.setSelectionRange(next.length, next.length));
    }
  }

  async function restart() {
    if (controlsDisabled || !session) return;
    const ok = await run('reset', async () => {
      await guidedSession.flush();
      if (!mountedRef.current) return;
      await guidedSession.reset(session);
    });
    if (!ok || !mountedRef.current) return;
    if (projectPath) clearBrainstorm(browserStorage(), projectPath);
    setMessages([]);
    setRespondingModels([]);
    setScenario(null);
    setTurn(null);
    setPreviousTurn(null);
    setTyping(null);
    setInput('');
    setError(null);
    setLaunchNotReady([]);
    setFailedText(null);
    setRetryError(null);
    setRecommendation(null);
    setRevisionPending(false);
    closeConfirmation();
    onResetSubscriptionOnly?.();
    revisionPrior.current = '';
    initializedSelection.current = false;
    appliedLabTokenRef.current = null;
    setLabLineupApplied(null);
    setEditorVersion(version => version + 1);
    rfc.edit('');
    setClearedPasteParent(null);
    setPasted(null);
    setRequestedPasteReview(null);
    setRecommendError(null);
    appliedCarriedDraftTokenRef.current = null;
    lastLocalCarry.current = null;
    setShowRfc(false);
  }

  function launch() {
    if (!canConfirm || !session || repairBlocked) return;
    if (policyBlocked) return;
    void launchFlight.current(async () => {
      onBusyChange?.(true);
      setBusyAction('launch');
      setError(null);
      setLaunchNotReady([]);
      let warnings: readonly RoleFallbackWarning[] = [];
      let dispatched = !!pendingLaunch;
      try {
        // A new launch checks the workspace and tools again first; a saved pending request is only replayed.
        // The server's own check before starting still follows.
        if (!pendingLaunch && checkReadiness && !(await checkReadiness(request.lineup))) {
          if (mountedRef.current) closeConfirmation();
          return ''; // Nothing was saved or sent; the reason shows next to the launch card.
        }
        if (!mountedRef.current) return '';
        // An earlier editor save can reveal a request prepared in another window.
        const flushed = !pendingLaunch ? await guidedSession.flush() : session;
        if (!mountedRef.current) return '';
        if (!pendingLaunch && flushed.workflow.guided_pending_launch) throw new PendingLaunchConflict();
        const launchReq = { ...request, ...repairFields, ...(lock !== undefined ? { subscription_only: lock } : {}) };
        let runId: string;
        if (!pendingLaunch && typeof flushed.revision === 'number') {
          // Collapse draft, workflow, request ID and frozen pending launch into one conditional PUT.
          const sameParent = !flushed.active_run_id || flushed.workflow.guided_launch_parent === flushed.active_run_id;
          const requestId = sameParent && flushed.workflow.launch_request_id
            ? flushed.workflow.launch_request_id : createLaunchRequestId();
          const payload: LaunchPayload = { ...launchReq, launch_request_id: requestId };
          guidedSession.save({
            ...(pasting ? { brainstorm: { latest_rfc_draft: request.rfc_markdown, guided_pasted_rfc: request.rfc_markdown } } : {}),
            workflow: {
              ...workflowUpdate(selectedLineup, mode, preset, (selectedLineup as RecommendedLineup & { size?: ProjectSize }).size),
              launch_request_id: requestId,
              guided_pending_launch: JSON.stringify(payload),
              guided_launch_parent: flushed.active_run_id,
            },
          });
          await guidedSession.flush();
          if (!mountedRef.current) return '';
          dispatched = true;
          setPendingLaunch(payload);
          const result = await (api ?? defaultApi()).startRun(payload);
          if (typeof result.session_revision === 'number') guidedSession.syncRevision?.(result.session_revision);
          warnings = result.warnings ?? [];
          runId = result.run_id;
        } else {
          // A pasted RFC becomes this run's blueprint draft, so a later revision or replan starts from it.
          if (pasting && !pendingLaunch) {
            guidedSession.save({ brainstorm: { latest_rfc_draft: request.rfc_markdown, guided_pasted_rfc: request.rfc_markdown } });
          }
          // Preview edits stay ephemeral until the user explicitly confirms this launch.
          if (!pendingLaunch) {
            saveWorkflow(selectedLineup, mode, preset,
              (selectedLineup as RecommendedLineup & { size?: ProjectSize }).size);
          }
          runId = await startKeyedLaunch({ api: api ?? defaultApi(), session, persistence: guidedSession,
            pending: pendingLaunch, onPrepared: (payload) => { dispatched = true; if (mountedRef.current) setPendingLaunch(payload); },
            request: launchReq,
            onWarnings: (next) => { warnings = next; } });
        }
        // The lean switch is a choice for this run only.
        guidedSession.save({ workflow: { guided_pending_launch: null, guided_lean_flow: null } });
        await guidedSession.flush().catch(() => {});
        if (!mountedRef.current) return runId;
        const launchedLineup = request.lineup;
        if (!revisionLaunch) {
          // Workspace reuses its confirmed team. What the budget or Settings picked belongs to the blueprint and run.
          const automatic = launchedLineup.budget !== undefined && !launchedLineup.customized;
          const reusable = automatic || selectedLineup.remembered ? lineup : launchedLineup;
          const modelOverrides = reusable.model_overrides ?? {};
          const profile = matchSavedProfile(profiles,
            { ...selectedLineup, roles: reusable.roles, model_overrides: modelOverrides },
            request.mode === 'panel' ? { selected: request.panelists, recommended: activeRecommendation?.panelists } : undefined);
          void services.saveLastUsedLineup({
            roles: reusable.roles,
            model_overrides: modelOverrides,
            profile_id: profile?.id ?? null,
            profile_name: profile?.name ?? null,
            ...(request.panelists?.length ? { panelists: request.panelists } : {}),
          }).then(() => onLastUsedSaved?.()).catch(() => {});
        }
        if (request.panelists?.length) setLastCustomPanelists(request.panelists);
        setPendingLaunch(null);
        setLeanFlow(true);
        closeConfirmation();
        if (warnings.length) onLaunched(runId, warnings);
        else onLaunched(runId);
        return runId;
      } catch (failure) {
        if (!mountedRef.current) throw failure;
        if (failure instanceof PendingLaunchConflict || isSessionConflictError(failure)) {
          closeConfirmation();
        } else if (failure instanceof ApiError && failure.status === 403) {
          // Refused before a run was created, so there is no request to retry.
          setPendingLaunch(null);
          guidedSession.save({ workflow: { guided_pending_launch: null } });
          void guidedSession.flush().catch(() => {});
          setError(localizeGuidedError(failure, locale));
        } else if (!dispatched) {
          setPendingLaunch('recheck');
          closeConfirmation();
          setError(`${m3.launch.notSent} ${localizeGuidedError(failure, locale)}`);
        } else if (failure instanceof ApiError && failure.status === 400 && failure.data?.blocked_providers?.length) {
          setPendingLaunch(null);
          guidedSession.save({ workflow: { guided_pending_launch: null, launch_request_id: null } });
          void guidedSession.flush().catch(() => {});
          const blockedProviders = failure.data.blocked_providers;
          setConfirmationState(current => current && { ...current, blockedProviders });
        } else if (failure instanceof RepairPlanChangedError) {
          // No run was created. Drop the stale authorization and its request ID, show the new path and ask again.
          setPendingLaunch(null);
          guidedSession.save({ workflow: { guided_pending_launch: null, launch_request_id: null } });
          void guidedSession.flush().catch(() => {});
          setRepairAllow(failure.snapshot.allow_repair_effort_step_up);
          if (!repair.replace(failure.snapshot)) repair.retry();
          setRepairChanged(true);
        } else if (failure instanceof ApiError && failure.code === 'LAUNCH_PREFLIGHT') {
          const notReady = failure.data?.not_ready ?? [];
          setLaunchNotReady(notReady);
          const fallback = failure.data?.fallback;
          if (fallback) {
            if (pasting) setPasted({ text: request.rfc_markdown, recommendation: fallback });
            else setRecommendation(fallback);
            const code = panelFailureCode(fallback) ?? failure.data?.codes?.find((item) => PANEL_FAILURE_CODES.has(item));
            if (code) setPanelError(m3.recommendation.reasons[code as keyof typeof m3.recommendation.reasons] ?? failure.message);
            if (mode === 'panel' && !(allowReplanLaunch && hasReplanParent(session))) {
              setMode('overnight');
              setPreset(fallback.preset);
              saveWorkflow(selectedLineup, 'overnight', fallback.preset);
            }
          }
          setPendingLaunch(null);
          closeConfirmation();
          guidedSession.save({ workflow: { guided_pending_launch: null } });
          void guidedSession.flush().catch(() => {});
          if (!notReady.length) setError(m3.launch.preflightFailed);
        } else {
          setError(`${localizeGuidedError(failure, locale)} ${m3.launch.uncertain}`);
        }
        throw failure;
      } finally {
        if (mountedRef.current) {
          setBusyAction(null);
          onBusyChange?.(false);
        }
      }
    }).catch(() => {});
  }

  const waitingText = phase === 'understanding'
    ? labels.waitUnderstanding
    : phase === 'drafting' ? labels.waitDrafting : labels.waitSlow;
  const exampleButton = (item: BrainstormScenario) => (
    <button
      key={item.id}
      type="button"
      className="guided-brainstorm__scenario"
      disabled={inputDisabled}
      aria-pressed={scenario === item.id}
      onClick={() => pickExample(item)}
    >
      {zh ? item.title_zh : item.title_en}
    </button>
  );

  const formatModels = useMemo(() => {
    // Reversed, so the first entry of a repeated model ID wins.
    const tiers = new Map([...catalog.models].reverse().map((model) => [model.id, model.cost_tier]));
    return models.models.map((option) => ({ ...option, cost_tier: option.cost_tier ?? tiers.get(option.model) }));
  }, [models.models, catalog.models]);
  const formatDisabledReason = modelsLoading || !catalogLoaded ? m3.l0Model.loading
    : modelError ?? (budget === null ? m3.launch.budgetLoading : undefined);
  const pasteDraftActions = {
    hints,
    locale,
    onCarryDraft: !busy && rfc.markdown.trim() ? carryDraftToChat : undefined,
    models: formatModels,
    budgetProfile: budget === 'unavailable' ? undefined : budget ?? undefined,
    workspaceId: sessionWorkspacePath ?? projectPath,
    formatRfc: formatDisabledReason === undefined ? services.formatRfc?.bind(services) : undefined,
    formatDisabledReason,
  };

  return (
    <div className="guided-brainstorm">
      <section className="guided-brainstorm__chat">
        {!pasting ? (
          <>
            <div className="guided-brainstorm__toolbar">
              <fieldset className="guided-brainstorm__model-controls" disabled={controlsDisabled}>
                <MemoModelSwitcher models={models.models} selected={modelChoice} autoSelected={models.auto_selected}
                  loading={modelsLoading || !catalogLoaded} error={modelError} catalog={catalog} quotas={quotas}
                  retryRound={retryRound} readFailed={catalogError != null || modelError != null}
                  nowSec={quotaNowSec} onChange={changeModel} onRetry={retryModels} />
              </fieldset>
              {started ? (
                <button type="button" className="guided-brainstorm__restart" onClick={() => setConfirmRestart(true)} disabled={controlsDisabled}>
                  {labels.restart}
                </button>
              ) : null}
              {active && confirmRestart ? (
                <Modal open title={labels.restartConfirm} onClose={() => setConfirmRestart(false)}>
                  <p>{labels.restartConfirmBody}</p>
                  <div className="guided-brainstorm__restart-actions">
                    <Button variant="ghost" className="guided-brainstorm__restart-cancel" onClick={() => setConfirmRestart(false)}>
                      {m3.session.cancel}
                    </Button>
                    <Button variant="default" primary className="guided-brainstorm__restart-confirm"
                      onClick={() => { setConfirmRestart(false); void restart(); }}>
                      {labels.restartConfirmAction}
                    </Button>
                  </div>
                </Modal>
              ) : null}
            </div>
            {!started ? (
              <div className="guided-brainstorm__opening">
                <h3 className="guided-brainstorm__heading">{revisionPending ? m3.revision.title : labels.openTitle}</h3>
                <p className="guided-brainstorm__input-hint">{revisionPending ? m3.failed.replanHint : labels.openHint}</p>
              </div>
            ) : null}
            {started ? (
              <ol
                ref={transcriptRef}
                className="guided-brainstorm__transcript"
                aria-live="polite"
                aria-busy={typing !== null}
                onClick={() => setTyping(null)}
              >
                {messages.map((message, index) => (
                  <BrainstormTurn
                    key={index}
                    message={typing?.index === index ? { ...message, content: typing.frames[typing.step] } : message}
                    modelLabel={m3.brainstorm.respondingModel}
                    respondingModel={respondingModels[index] ?? m3.brainstorm.modelUnknown}
                    streaming={typing?.index === index && typing.step < typing.frames.length - 1}
                  />
                ))}
                {pendingText !== null ? <BrainstormTurn message={{ role: 'user', content: pendingText }} /> : null}
              </ol>
            ) : null}
            {question ? (
              <div className="guided-brainstorm__options" role="group" aria-label={question}>
                {(turn?.guide.options ?? []).map((option) => (
                  <button key={option} type="button" className="guided-brainstorm__option" disabled={sendDisabled}
                    onClick={() => void sendText(option)}>
                    <MarkdownInline text={option} locale={locale} disableLinks />
                  </button>
                ))}
                <button
                  type="button"
                  className="guided-brainstorm__option guided-brainstorm__option--unsure"
                  disabled={sendDisabled}
                  onClick={() => void sendText(labels.notSure)}
                >
                  {labels.notSure}
                </button>
              </div>
            ) : null}
            {busyAction === 'send' ? (
              <p className="guided-brainstorm__waiting" role="status" aria-live="polite">{waitingText}</p>
            ) : null}
            {!typing && (retryError || turn?.error) && !busy ? (
              <div className="guided-brainstorm__failure" role="alert">
                <p>{retryError ? `${m3.brainstorm.offlineGuard} ${retryError}` : labels.liveFailed(turn!.error!)}</p>
                <button type="button" className="guided-brainstorm__retry" disabled={sendDisabled} onClick={retry}>
                  {retryError ? m3.brainstorm.retry : labels.retry}
                </button>
              </div>
            ) : null}
          </>
        ) : null}
        {error && !busy && !confirming ? (
          <div className="guided-brainstorm__failure" role="alert">
            <p>{error}</p>
            {failedText && !pasting ? (
              <button type="button" className="guided-brainstorm__retry" disabled={sendDisabled} onClick={retry}>{labels.retry}</button>
            ) : null}
          </div>
        ) : null}
        {!session && guidedSession.loading ? <p role="status">{m3.session.loading}</p> : null}
        {!session && guidedSession.error ? <p role="alert">{m3.session.loadFailed} {localizeGuidedError(guidedSession.error, locale)}</p> : null}
        {session && !sessionMatches && !guidedSession.needsLaunchCheck && busyAction !== 'reset' ? <p role="alert">{m3.brainstorm.stale}</p> : null}
        {session && guidedSession.error ? (
          <div className="guided-brainstorm__failure" role="alert">
            <p>{guidedSession.needsLaunchCheck ? m3.session.checkLaunch
              : `${m3.session.saveFailed} ${localizeGuidedError(guidedSession.error, locale)}`}</p>
            <button type="button" className="guided-brainstorm__retry" disabled={guidedSession.saving}
              onClick={() => { void guidedSession.flush().catch(() => {}); }}>
              {guidedSession.needsLaunchCheck ? m3.session.recheck : m3.session.retrySave}
            </button>
          </div>
        ) : null}
        {!pasting ? (
          <>
            <form className="guided-brainstorm__composer" onSubmit={submit}>
              <textarea
                ref={inputRef}
                className="guided-brainstorm__input"
                value={input}
                placeholder={revisionPending && !started ? m3.revision.placeholder : labels.inputPlaceholder}
                aria-label={started ? labels.inputPlaceholder : revisionPending ? m3.revision.title : labels.openTitle}
                aria-describedby={hintId}
                rows={started ? 2 : 3}
                disabled={inputDisabled}
                onChange={(event) => {
                  if (workspaceSwitchPending) return;
                  const value = event.target.value;
                  inputEdits.current++;
                  setInput(value);
                  if (sessionReady) guidedSession.save({ brainstorm: { guided_input: value } });
                }}
                onKeyDown={onKeyDown}
              />
              <button type="submit" className="guided-brainstorm__send" data-primary={composerPrimary ? 'true' : undefined}
                disabled={sendDisabled || !input.trim()}>
                {labels.send}
              </button>
            </form>
            <p id={hintId} className="guided-brainstorm__input-hint">{labels.inputHint}</p>
            {!started && !revisionPending ? (
              <div className="guided-brainstorm__examples">
                <p className="guided-brainstorm__label">{labels.examplesTitle}</p>
                <div className="guided-brainstorm__scenarios">{FEATURED_SCENARIOS.map(exampleButton)}</div>
                <details className="guided-brainstorm__more">
                  <summary>{labels.moreExamples}</summary>
                  <div className="guided-brainstorm__scenarios">{OTHER_SCENARIOS.map(exampleButton)}</div>
                </details>
              </div>
            ) : null}
          </>
        ) : null}
        {/* The fast lane keeps this slot on the first screen and in the lane, so typing never loses focus. */}
        <div hidden={!showPasteEditor} className={pasting ? 'guided-brainstorm__paste'
          : showPasteEditor ? 'guided-brainstorm__paste guided-brainstorm__paste--entry' : undefined}>
          {showPasteEditor && <h3 className="guided-brainstorm__heading">{beforeRfc}<Term id="rfc">RFC</Term>{afterRfc}</h3>}
          <RfcStep key={`${session?.active_run_id ?? ''}:${editorVersion}`} hidden={!showPasteEditor || !active}
            onFormatRetentionChange={formatRetention?.onChange}
            rfc={rfc} onChange={editPasted} readOnly={!!launchAttempt || !sessionReady}
            entryMode={active && !confirming ? entry : undefined}
            placeholder={paste.hint} {...pasteDraftActions} />
          {pasting ? (
            <button type="button" className="guided-brainstorm__entry-switch" disabled={controlsDisabled}
              data-primary={composerPrimary && !recommendError && !needsPasteReview ? 'true' : undefined}
              onClick={() => changeEntry('chat')}>{paste.switchToChat}</button>
          ) : null}
          {needsPasteReview && (
            <button type="button" className="guided-brainstorm__entry-switch guided-brainstorm__review-draft"
              disabled={busy || !sessionReady} data-primary={composerPrimary ? 'true' : undefined}
              onClick={() => setRequestedPasteReview(rfc.markdown)}>{paste.reviewDraftLaunch}</button>
          )}
        </div>
        {!showPasteEditor && (
          <button type="button" className="guided-brainstorm__entry-switch" disabled={controlsDisabled}
            onClick={() => changeEntry('paste')}>{revisingParent ? paste.switchToEdit : paste.switchToPaste}</button>
        )}
        {launchConflict ? <div className="guided-brainstorm__failure" role="alert">
          <p>{launchConflict} {m3.launch.resolveConflict}</p>
        </div> : recommending ? <p className="guided-brainstorm__waiting" role="status">{paste.recommending}</p> : null}
        {recommendError && !launchConflict ? (
          <div className="guided-brainstorm__failure" role="alert">
            <p>{paste.recommendFailed} {recommendError}</p>
            <button type="button" className="guided-brainstorm__retry"
              data-primary={composerPrimary && pasting ? 'true' : undefined}
              onClick={() => { setRecommendError(null); setRecommendAttempt((value) => value + 1); }}>{paste.retry}</button>
          </div>
        ) : null}
        {/* Launch: the recommendation card spans the chat column; the sidebar keeps the blueprint itself. */}
        {revisionLaunch && selectedLineup.remembered !== false ? (
          <p className="guided-brainstorm__hint" role="note">{m3.revision.inheritedWorkflow}</p>
        ) : null}
        {(pasting ? !!rfc.markdown.trim() && !!pasted : canLaunch(card) && !!recommendation && !revisionPending) && replanLaunchBlocked ? (
          <p className="guided-brainstorm__hint" role="note">{zh
            ? '当前无法关联已停止的上一轮运行；修订后的蓝图已保留，暂不能安全启动。'
            : 'The start endpoint cannot attach the stopped run. The revised blueprint is saved until it can be started safely.'}</p>
        ) : null}
        {labLineupApplied && (
          <p className="guided-launch__lab-notice" data-lab-lineup="true" role="status">
            {MESSAGES[locale].guided.labLineup.notice}
            {labLineupApplied.kept.length > 0 && ` · ${MESSAGES[locale].guided.labLineup.kept(
              labLineupApplied.kept.map((role) => translateRole(role, locale)).join(', '),
            )}`}
          </p>
        )}
        {shownRecommendation && !launchConflict ? (
          <GuidedLaunchBar recommendation={shownRecommendation} lineup={selectedLineup} mode={mode}
            active={active} launchResult={confirmationResult} sceneOffer={sceneOffer}
            quotas={quotas} subscriptionOnly={lock === true}
            policySlot={typeof policySlot === 'function'
              ? !revisionLaunch && policySlot({ summary, subscriptionOnly: lock === true, disabled: busy || !!pendingLaunch })
              : policySlot}
            onOpenSetup={onOpenSetup} onOpenProviders={onOpenProviders}
            primary={!suppressPrimary && !confirmRestart}
            lineupEditorRequested={lineupEditorRequested}
            onLineupEditorOpened={onLineupEditorOpened}
            upgradeSession={upgradeSession}
            upgradeContext={!revisionLaunch && !pendingLaunch && upgradeClient && guidedSession.workspace ? {
              client: upgradeClient, workspace: guidedSession.workspace,
              request,
              sceneMode: () => upgradeClient.getSceneMode(),
            } : undefined}
            onSceneModeUpdated={onSceneModeUpdated}
            onCatalogUpdated={setCatalog}
            onUpgradesApplied={applyUpgrades}
            previousSize={previousSize} showSwitch={showSwitch} panelFailure={panelError}
            notReady={launchNotReady} authUnverified={authUnverified}
            panelists={request.panelists} onPanelistsChange={setCustomPanelists}
            panelAutoTeam={panelAutoTeam}
            savedPanelists={restorablePanelists}
            onRestoreSavedPanelists={restorablePanelists ? () => setCustomPanelists(restorablePanelists) : undefined}
            providers={readyProviders} catalog={catalog} profiles={profiles}
            pending={busyAction === 'launch'} disabled={!canConfirm || repairBlocked}
            locked={!!pendingLaunch || (allowReplanLaunch && hasReplanParent(session))}
            onLineupChange={changeLineup} onModeChange={changeMode}
            onSwitch={() => {
              setMode(shownRecommendation.mode);
              setPreset(shownRecommendation.preset);
              setShowSwitch(false);
            }}
            onDismissSwitch={() => setShowSwitch(false)}
            onLaunch={openConfirmation}
            flow={flowLine(flow, request.lineup.size, m3)}
            leanFlow={flow !== 'inherited' && flow?.switchable
              ? { checked: request.lean_flow !== false, onChange: changeLeanFlow } : null}
            leanTeam={flow !== 'inherited' && flow?.flow === 'lean'}
            pauseAfterPlan={revisionLaunch ? null
              : { checked: request.pause_after_plan === true, onChange: setPauseAfterPlan }}
            confirmation={confirmation} onConfirm={launch} onCancelConfirm={closeConfirmation}
            onBindingRowChange={pendingLaunch ? undefined : changeRow}
            sceneModeOn={request.scenes !== undefined}
            repairPreview={repairView}
            onOpenSceneSettings={onOpenSceneSettings}
            budget={budgetLabel} runLimits={limitsLabel} onOpenBudget={onOpenBudget} configIsDefault={configIsDefault} />
        ) : null}
        {shownRecommendation && firstUse === 'first' && firstUseBlocked ? (
          <div className="guided-brainstorm__failure guided-brainstorm__failure--launch-blocked guided-brainstorm__first-use" role="alert">
            <p>{m3.lineup.firstUse.blocked}</p>
          </div>
        ) : null}
        {shownRecommendation && launchBlock ? (
          <div className="guided-brainstorm__failure guided-brainstorm__failure--launch-blocked" role="alert">
            <p>{m3.readiness.launchBlocked.replace('{reason}', launchBlock)}</p>
            {openBlock ? (
              <button type="button" className="guided-brainstorm__retry guided-brainstorm__open-setup" onClick={openBlock}>
                {providerBlock ? MESSAGES[locale].settings.providers : m3.readiness.openSetup}
              </button>
            ) : null}
          </div>
        ) : null}
      </section>

      {pasting ? (
        <aside className="guided-brainstorm__card" aria-label={paste.previewTitle}>
          <h3 className="guided-brainstorm__heading">{paste.previewTitle}</h3>
          {rfc.markdown.trim() ? (
            <RfcPreview key={`${session?.workspace_path ?? ''}:${editorVersion}`} markdown={rfc.markdown} />
          ) : (
            <p className="guided-brainstorm__empty">{paste.previewEmpty}</p>
          )}
        </aside>
      ) : (
        <aside className={`guided-brainstorm__card${showRfc ? ' guided-brainstorm__card--fill' : ''}`} aria-label={labels.blueprintTitle}>
          <h3 className="guided-brainstorm__heading"><Term id="blueprint-card">{labels.blueprintTitle}</Term></h3>
          {shownTurn?.offline && !shownTurn.error ? (
            <p className="guided-brainstorm__offline" role="note">{labels.offlineNotice}</p>
          ) : null}
          {card?.title ? <p className="guided-brainstorm__title"><MarkdownInline text={card.title} locale={locale} /></p> : null}
          {shownTurn ? (
            <p className="guided-brainstorm__progress-text">
              {labels.progress(progress.clear, progress.total)}
              {progress.assumed > 0 ? labels.progressAssumed(progress.assumed) : ''}
            </p>
          ) : (
            <p className="guided-brainstorm__empty">{labels.emptyCard}</p>
          )}
          <ul className="guided-brainstorm__checklist">
            {checklist.map((item) => (
              <li key={item.id} className={`guided-brainstorm__item guided-brainstorm__item--${item.status}`}>
                <div className="guided-brainstorm__item-head">
                  <span className="guided-brainstorm__item-label">{labels.items[item.id]}</span>
                  <span className="guided-brainstorm__item-status">{labels.statuses[item.status]}</span>
                </div>
                {item.value ? <p className="guided-brainstorm__item-value"><MarkdownInline text={item.value} locale={locale} /></p> : null}
                {shownTurn ? (
                  <button
                    type="button"
                    className="guided-brainstorm__item-edit"
                    disabled={controlsDisabled}
                    onClick={() => editItem(item.id)}
                  >
                    {labels.editItem}
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
          {shownTurn ? (
            <>
              <button
                type="button"
                className="guided-brainstorm__rfc-toggle"
                aria-expanded={showRfc}
                aria-controls={rfcId}
                onClick={() => setShowRfc((value) => !value)}
              >
                {showRfc ? labels.hideRfc : labels.showRfc}
              </button>
              {showRfc ? (
                <div id={rfcId} className="guided-brainstorm__rfc">
                  <MarkdownView markdown={shownTurn.rfc_markdown} />
                </div>
              ) : null}
            </>
          ) : null}
          {assumptions.length > 0 ? (
            <div className="guided-brainstorm__assumptions" role="note">
              <p>{labels.assumptionsTitle}</p>
              <ul>
                {assumptions.map((item) => (
                  <li key={item.id}>{labels.items[item.id]}: <MarkdownInline text={item.value} locale={locale} /></li>
                ))}
              </ul>
            </div>
          ) : null}
          {hint && !typing ? <p className="guided-brainstorm__hint">{hint}</p> : null}
        </aside>
      )}
    </div>
  );
}
