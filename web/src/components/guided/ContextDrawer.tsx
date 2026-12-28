import './ContextDrawer.css';
import { recoveryCopy } from './recoveryCopy';
import { Fragment, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import {
  ApiError, type ApprovalPolicySnapshot, type BatonApiClient, type BlockedScope, type DecisionKind, type OpenDecision, type ResolveRunRequest,
  type RunApprovalState, type RunSnapshot, type UpdateRunApprovalPolicyRequest, type UpdateRunApprovalPolicyResult,
} from '../../api/client';
import { computeLiveSeconds, formatDurationSec, isRunStatusActive, useLiveClock } from '../../engine/liveClock';
import { mapRunStatusToExecutionState, type LiveRunGraphView } from '../../engine/liveRunGraph';
import { groupFindingsByCheck, latestPlanLint } from '../../engine/planLint';
import { formatBlockedScope } from '../../i18n/blockedScope';
import { eventPayload, translateTier } from '../../i18n/liveEvents';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderModel, translateRole } from '../../i18n/presets';
import { taskDomain } from '../../engine/taskDomain';
import { isRunLimitKey, limitPauseNotice, limitUsageRows, resumeAllowanceLabel } from '../../i18n/runLimits';
import { gatesForPreset, isPolicyGateKind, type ApprovalGate } from '../../policy/approvalPolicy';
import { isRunArchived, LIVE_EVENT_LIMIT } from '../../state/runStore';
import type { ExecutionState, ModelTelemetry, RunLimits, RunListItem, WorkflowNode } from '../../types/graph';
import { BattleReportModal, useBattleReport } from '../inspector/BattleReportModal';
import { formatReportedUsd, formatTokenCount, usageCoverage } from '../inspector/billingFormat';
import { NODE_HANDLES } from '../nodes/nodeHandles';
import { ApprovalPolicyPicker } from '../settings/ApprovalPolicyPicker';
import { useTermRegistry } from '../term/TermHost';
import { Chevron } from '../ui/Chevron';
import { InspectorPanel } from '../ui/InspectorPanel';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { MarkdownInline } from '../ui/MarkdownView';
import { RollingNumber } from '../ui/RollingNumber';
import { FailureDiagnosisSummary, type FailureDiagnosisBinding } from './FailureDiagnosisSummary';
import { FailureRecoverySection, type RepairFailureSummary } from './FailureRecoverySection';
import { cleanHumanPrompt } from './GuidedDecisionModal';
import { closeAllOverlays } from '../../lib/overlay';
import { Badge } from '../ui/badge';
import { PanelTraceDetails, PanelTraceSection, type PanelTraceLoadState } from './PanelTraceSection';
import { isPanelNodeId } from './panelTrace';
import { activeProviderQuotas, QuotaStatusSection } from './QuotaStatus';

/** Who the drawer shows, in priority order: a pending decision, the selected object, the run overview. */
export type DrawerOwner = 'decision' | 'task' | 'node' | 'handoff' | 'overview';

type DetailsStorage = Pick<Storage, 'getItem' | 'setItem'>;

export function drawerDetailsKey(panel: DrawerOwner): string {
  return `vibebaton.drawerDetails.${panel}`;
}

/** Whether the user last expanded the technical details of this panel type; collapsed when unknown. */
export function readDrawerDetails(storage: Pick<Storage, 'getItem'> | null, panel: DrawerOwner): boolean {
  try { return storage?.getItem(drawerDetailsKey(panel)) === 'open'; } catch { return false; }
}

export function writeDrawerDetails(storage: Pick<Storage, 'setItem'> | null, panel: DrawerOwner, open: boolean): void {
  try { storage?.setItem(drawerDetailsKey(panel), open ? 'open' : 'closed'); } catch { /* Storage may be unavailable. */ }
}

export function browserStorage(): DetailsStorage | null {
  try { return typeof window === 'undefined' ? null : window.localStorage ?? null; } catch { return null; }
}

/** The last six characters of a run ID, the suffix its branches and worktrees use. */
export function shortRunId(runId: string): string {
  return runId.slice(-6);
}

/** A run's short ID in monospace, with the full ID on hover. */
export function ShortRunId({ runId }: { runId: string }) {
  return <code className="run-short-id" title={runId}>{shortRunId(runId)}</code>;
}

/** The docked panel of Build. Its header names the kind of content; each panel names its own object. */
export function ContextDrawer({ locale, owner, pendingSelectionNotice = false, children }: {
  locale: Locale; owner: DrawerOwner; pendingSelectionNotice?: boolean; children?: ReactNode;
}) {
  const { guided, landing, palette } = MESSAGES[locale];
  const title = owner === 'overview' ? guided.relay.overview.title
    : owner === 'task' ? guided.nodeDetail.title
      : owner === 'decision' ? palette.groups.inbox : guided.relay.drawerAria;
  return (
    <InspectorPanel title={title} ariaLabel={guided.relay.drawerAria}>
      <div className="context-drawer" data-owner={owner}>
        {pendingSelectionNotice ? (
          <p className="context-drawer__notice" role="status" data-pending-selection="true">{landing.pendingSelection}</p>
        ) : null}
        {children}
      </div>
    </InspectorPanel>
  );
}

/** One panel of the drawer; a panel that is not the owner stays mounted, hidden and out of reach. */
export function DrawerPanel({ panel, owner, children }: { panel: DrawerOwner; owner: DrawerOwner; children?: ReactNode }) {
  const termRegistry = useTermRegistry();
  const isHidden = panel !== owner;
  useLayoutEffect(() => { termRegistry.refresh(); }, [termRegistry, isHidden]);
  return <section className="context-drawer__panel" data-panel={panel} hidden={isHidden}>{children}</section>;
}

/** The recorded and planned lines around a node: the way to a handoff without pointing at its line on the map. */
export function NodeHandoffs({ nodeId, edges, labelOf, locale, onSelect }: {
  nodeId: string;
  edges: readonly { id: string; source: string; target: string }[];
  labelOf(nodeId: string): string;
  locale: Locale;
  onSelect(edgeId: string): void;
}) {
  const copy = MESSAGES[locale].guided.relay;
  const around = edges.filter((edge) => edge.source === nodeId || edge.target === nodeId);
  if (!around.length) return null;
  return (
    <section className="context-drawer__section" data-field="node-handoffs">
      <h3>{copy.nodeHandoffs}</h3>
      <ul className="context-drawer__rows">
        {around.map((edge) => (
          <li key={edge.id}>
            <button type="button" className="context-drawer__task" data-edge={edge.id} onClick={() => onSelect(edge.id)}>
              <span className="context-drawer__label">{edge.target === nodeId ? copy.receivedFrom : copy.passedTo}</span>
              <span className="context-drawer__row-main">{labelOf(edge.target === nodeId ? edge.source : edge.target)}</span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Technical details, collapsed by default; only the user's own toggle is remembered, per panel type. */
export function DrawerDetails({ panel, locale, children, primary = false }: {
  panel: DrawerOwner; locale: Locale; children?: ReactNode; primary?: boolean;
}) {
  const bodyId = useId();
  const [open, setOpen] = useState(() => readDrawerDetails(browserStorage(), panel));
  const termRegistry = useTermRegistry();
  useLayoutEffect(() => { termRegistry.refresh(); }, [termRegistry, open]);
  return (
    <div className="context-drawer__details">
      <button type="button" className="context-drawer__details-toggle" aria-expanded={open} aria-controls={bodyId}
        data-primary={primary ? 'true' : undefined}
        onClick={() => { setOpen(!open); writeDrawerDetails(browserStorage(), panel, !open); }}>
        <Chevron open={open} /> {MESSAGES[locale].guided.relay.details}
      </button>
      <div id={bodyId} className="context-drawer__details-body" hidden={!open}>{children}</div>
    </div>
  );
}

/** Summarize reported cost for one node role; never fabricates $0.00 when usage is unreported. */
function formatNodeRoleCost(
  node: WorkflowNode,
  state: ExecutionState,
  models: readonly ModelTelemetry[] | undefined,
  skippedPlanner: boolean,
  hasModelRecord: boolean,
  locale: Locale,
): string {
  const relay = MESSAGES[locale].guided.relay;
  if (skippedPlanner) return relay.node.notCalled;
  if (!node.role || node.type === 'human_gate_node') return relay.node.noModelCall;
  const matched = (models ?? []).filter((item) => item.role === node.role);
  if (matched.length === 0) {
    return hasModelRecord ? formatReportedUsd(null, locale) : (state === 'idle' ? relay.node.notCalled : relay.unknown);
  }
  const reported = matched.filter((item) => typeof item.cost_usd === 'number' && Number.isFinite(item.cost_usd));
  if (reported.length === 0) return formatReportedUsd(null, locale);
  const totalCost = reported.reduce((sum, item) => sum + (item.cost_usd ?? 0), 0);
  const formatted = formatReportedUsd(totalCost, locale);
  if (reported.length < matched.length) {
    const reportedCalls = reported.reduce((sum, item) => sum + item.calls, 0);
    const totalCalls = matched.reduce((sum, item) => sum + item.calls, 0);
    const cov = usageCoverage({ reported_calls: reportedCalls, total_calls: totalCalls }, locale);
    return cov ? `${formatted} · ${cov}` : formatted;
  }
  return formatted;
}

/** Planner, milestone review, final gate and panel nodes. */
export function RelayNodePanel({
  node, state, locale, models, leanFlow = false, panelTrace, focusProposalId, onSelectProposal,
}: {
  node: WorkflowNode;
  state: ExecutionState;
  locale: Locale;
  models?: readonly ModelTelemetry[];
  leanFlow?: boolean;
  panelTrace?: PanelTraceLoadState;
  focusProposalId?: string | null;
  onSelectProposal?: (memberId: string, proposalId: string) => void;
}) {
  const copy = MESSAGES[locale].guided;
  const relay = copy.relay;
  const { provider, model, duration_sec: duration } = node.config ?? {};
  const modelText = formatProviderModel(typeof provider === 'string' ? provider : null, typeof model === 'string' ? model : null);
  const skippedPlanner = leanFlow && node.id === 'live-planner' && !modelText;
  const handles = NODE_HANDLES[node.type];
  const costText = formatNodeRoleCost(node, state, models, skippedPlanner, Boolean(modelText), locale);
  const showPanelTrace = Boolean(panelTrace && isPanelNodeId(node.id));
  return (
    <>
      <header className="context-drawer__head">
        <h2 className="context-drawer__title">{node.label}</h2>
      </header>
      <div className="context-drawer__upper">
        {relay.node.kinds[node.type] ? <p>{relay.node.kinds[node.type]}</p> : null}
        <details><summary>{relay.node.portsTitle}</summary>
          <dl className="context-drawer__facts">
            {[...handles.targets, ...handles.sources].map((port) => <Fragment key={port}>
              <dt><code>{port}</code></dt><dd>{relay.node.ports[port]}</dd>
            </Fragment>)}
          </dl>
        </details>
        <p><span className="context-drawer__label">{relay.node.status}</span> <strong data-field="state">{relay.node.states[state]}</strong></p>
      </div>
      {showPanelTrace && panelTrace ? (
        <PanelTraceSection
          nodeId={node.id}
          locale={locale}
          panelTrace={panelTrace}
          focusProposalId={focusProposalId}
          onSelectProposal={onSelectProposal}
        />
      ) : null}
      <DrawerDetails panel="node" locale={locale}>
        <dl className="context-drawer__facts">
          <dt>{relay.node.role}</dt>
          <dd data-field="role">{node.role ? translateRole(node.role, locale) : relay.unknown}</dd>
          <dt>{copy.nodeDetail.model}</dt>
          <dd data-field="model">{skippedPlanner ? relay.node.skippedInLean : (modelText || relay.unknown)}</dd>
          <dt>{relay.node.cost}</dt>
          <dd data-field="cost">{costText}</dd>
          <dt>{copy.nodeDetail.elapsed}</dt>
          <dd data-field="elapsed">{typeof duration === 'number' ? formatDurationSec(duration, locale) : relay.unknown}</dd>
        </dl>
        {showPanelTrace && panelTrace ? (
          <PanelTraceDetails nodeId={node.id} locale={locale} panelTrace={panelTrace} />
        ) : null}
      </DrawerDetails>
    </>
  );
}

type ReportToast = (message: string, kind?: 'ok' | 'err') => void;

type RunReportClient = Pick<BatonApiClient, 'getRunReport' | 'getPricing' | 'syncPricing' | 'saveCustomPricing'>;
type RunApprovalClient = Partial<Pick<BatonApiClient, 'updateRunApprovalPolicy' | 'resolveRun'>>;
type RunOverviewClient = Partial<RunReportClient & Pick<BatonApiClient, 'getRun' | 'getRunOverviewEvents'>> & RunApprovalClient;

interface DrawerApprovalProps {
  /** Exemptions reported by a policy update for the supplied policy version. */
  newlyExemptDecisionIds?: readonly string[];
  /** Keep the saved policy and its exemptions when the workbench switches drawer owners. */
  onPolicyUpdated?: (runId: string, result: UpdateRunApprovalPolicyResult) => void;
  /** Refresh the run after a policy application or conflict. */
  onApprovalRefresh?: (runId: string) => void;
}

const RUN_REPORT_METHODS = ['getRunReport', 'getPricing', 'syncPricing', 'saveCustomPricing'] as const;
function hasRunReportClient(client: RunOverviewClient | undefined): client is RunReportClient {
  return RUN_REPORT_METHODS.every((method) => typeof client?.[method] === 'function');
}

/** Replay deferrals in event order, including when only the local window is available. */
function openDeferralCount(events: readonly Record<string, unknown>[]): number {
  const open = new Set<string>();
  for (const event of events.filter(isOverviewEvent)) {
    const { deferral_id: id, deferral_ids: resolved } = eventPayload(event);
    if (event.kind === 'scope_deferred' && typeof id === 'string' && id) open.add(id);
    if (event.kind === 'scope_deferred_resolved' && Array.isArray(resolved)) resolved.forEach((item) => open.delete(item));
  }
  return open.size;
}

const OVERVIEW_EVENT_KINDS: unknown[] = ['scope_deferred', 'scope_deferred_resolved', 'plan_lint_reported', 'plan_lint_failed'];
const isOverviewEvent = ({ kind }: Record<string, unknown>) => OVERVIEW_EVENT_KINDS.includes(kind);

/** The next window dropped the last event of the previous one, or holds an overview event the previous one did not. */
const missesOverviewEvents = (previous: RunSnapshot['events'], next: RunSnapshot['events']) =>
  !next.some(({ id }) => id === previous.at(-1)?.id)
    || next.some((event) => isOverviewEvent(event) && !previous.some(({ id, kind }) => id === event.id && kind === event.kind));

function useOverviewEvents(runId: string, events: RunSnapshot['events'], client?: RunOverviewClient) {
  // Deferrals and plan checks can predate the workbench's capped event window.
  const useFullHistory = Boolean(runId && events.length === LIVE_EVENT_LIMIT && client?.getRun);
  const [seen, setSeen] = useState({ client, runId, events, source: {} });
  let { source } = seen;
  if (seen.client !== client || seen.runId !== runId || seen.events !== events) {
    // The same run ID behind another client belongs to another workspace, so its history never carries over.
    if (seen.client !== client || seen.runId !== runId || missesOverviewEvents(seen.events, events)) source = {};
    setSeen({ client, runId, events, source });
  }
  const [history, setHistory] = useState<{ source: object; events?: RunSnapshot['events'] }>();
  useEffect(() => {
    if (!useFullHistory || !client?.getRun) return;
    let active = true;
    // An older service, or a client with only getRun, answers with the whole history. A failed read stores no events.
    void (client.getRunOverviewEvents?.(runId) ?? client.getRun(runId)).catch(() => undefined).then((run) => {
      if (active) setHistory({ source, events: run?.events.filter(isOverviewEvent) });
    });
    return () => { active = false; };
  }, [client, runId, source, useFullHistory]);
  if (!useFullHistory) return events;
  return history?.source === source ? history.events ?? events : undefined;
}

function readPlanCheck(events: RunSnapshot['events']) {
  const lintEvents = events.flatMap((event) => event.kind === 'plan_lint_reported' || event.kind === 'plan_lint_failed'
    ? [{ kind: event.kind, payload: eventPayload(event) }] : []);
  return { latest: latestPlanLint(lintEvents), failed: lintEvents.at(-1)?.kind === 'plan_lint_failed' };
}

function RunPlanCheck({ events, historyPending, locale }: {
  events: RunSnapshot['events']; historyPending: boolean; locale: Locale;
}) {
  const headingId = useId();
  const { latest, failed } = useMemo(() => readPlanCheck(events), [events]);
  if (historyPending && !latest && !failed) return null;

  const copy = MESSAGES[locale].guided.relay.overview.planLint;
  const counts = latest?.report.counts;
  const groups = latest ? groupFindingsByCheck(latest.report) : [];
  return (
    <section className="context-drawer__section context-drawer__plan-lint" aria-labelledby={headingId}>
      <h3 id={headingId}>{copy.title}</h3>
      {failed ? <p>{copy.failed}</p> : null}
      {counts ? (
        <ul className="context-drawer__rows context-drawer__plan-lint-counts">
          <li>{copy.warnings} <strong>{counts.warning}</strong></li>
          <li>{copy.info} <strong>{counts.info}</strong></li>
          <li>{copy.undetermined} <strong>{counts.undetermined}</strong></li>
        </ul>
      ) : null}
      {!latest && !failed && !historyPending ? <p>{copy.noRecord}</p> : null}
      {counts && counts.warning === 0 && counts.info === 0 && counts.undetermined === 0 ? <p>{copy.none}</p> : null}
      {latest?.relinted ? <p>{copy.relinted}</p> : null}
      {groups.length > 0 ? (
        <details>
          <summary><span>{copy.expand}</span><span>{copy.collapse}</span></summary>
          {groups.map(({ check, findings }) => (
            <div className="context-drawer__plan-lint-group" key={check}>
              <h4>{copy.checks[check]}</h4>
              <ul className="context-drawer__rows">
                {findings.map(({ milestone_id, task_id, criterion_id, subjects }, index) => {
                  const ids = [milestone_id, task_id, criterion_id].filter(Boolean);
                  return (
                    <li className="context-drawer__row-main" key={index}>
                      {ids.length > 0 ? <code>{ids.join(' · ')}</code> : null}
                      {subjects.map((subject, subjectIndex) => <code key={subjectIndex}>{subject}</code>)}
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </details>
      ) : null}
    </section>
  );
}

function newIdempotencyKey(prefix: string): string {
  const id = globalThis.crypto?.randomUUID?.() ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  return `${prefix}-${id}`;
}

function isConflict(failure: unknown): failure is ApiError {
  return failure instanceof ApiError && failure.status === 409;
}

function failureText(failure: unknown, fallback: string): string {
  return failure instanceof Error && failure.message ? failure.message : fallback;
}

interface PolicyApplyProgress {
  runId: string;
  version: number;
  busy: boolean;
  settled: ReadonlySet<string>;
  keys: ReadonlyMap<string, string>;
  failure?: unknown;
}

const EMPTY_DECISION_IDS: readonly string[] = [];

function usePolicyApply(
  runId: string,
  version: number | undefined,
  ids: readonly string[],
  locale: Locale,
  client: RunApprovalClient | undefined,
  onApprovalRefresh: ((runId: string) => void) | undefined,
) {
  const [progressByRun, setProgressByRun] = useState<Record<string, PolicyApplyProgress>>({});
  const pendingRuns = useRef(new Set<string>());
  const runProgress = progressByRun[runId];
  const current = runProgress?.runId === runId && runProgress.version === version ? runProgress : undefined;
  const remaining = current ? ids.filter((id) => !current.settled.has(id)) : ids;
  const conflict = isConflict(current?.failure) ? current.failure : undefined;
  const conflictedVersion = conflict?.data?.policy_version;
  const changed = MESSAGES[locale].approvalPolicy.decisionChanged;
  const error = current?.failure ? conflict ? changed : failureText(current.failure, changed) : undefined;
  const canApply = Boolean(client?.resolveRun && version !== undefined
    && (conflictedVersion === undefined || conflictedVersion === version));

  async function apply(note?: { decisionId: string; text: string }) {
    if (pendingRuns.current.has(runId) || !canApply || !client?.resolveRun || version === undefined || remaining.length === 0) return;
    pendingRuns.current.add(runId);
    const running: PolicyApplyProgress = {
      runId, version, busy: true, settled: current?.settled ?? new Set(), keys: current?.keys ?? new Map(),
    };
    setProgressByRun((previous) => ({ ...previous, [runId]: running }));
    const settled = new Set(running.settled);
    const keys = new Map(running.keys);
    let failure: unknown;
    try {
      for (const id of remaining) {
        const message = note?.decisionId === id ? note.text.trim() : '';
        const intent = JSON.stringify([id, message]);
        const key = keys.get(intent) ?? newIdempotencyKey('policy-apply');
        keys.set(intent, key);
        await client.resolveRun(runId, {
          decision: 'approve', decision_id: id, expected_policy_version: version, idempotency_key: key,
          ...(message ? { note: message } : {}),
          source: 'policy_apply',
        });
        settled.add(id);
      }
    } catch (error) {
      failure = error;
      const latest = isConflict(error) && error.code === 'RUN_STATE_CONFLICT' ? error.data as RunApprovalState : undefined;
      if (latest?.open_decisions) {
        const open = new Set(latest.open_decisions.map(({ decision_id }) => decision_id));
        for (const id of remaining) if (!open.has(id)) settled.add(id);
      }
    } finally {
      pendingRuns.current.delete(runId);
    }
    setProgressByRun((previous) => previous[runId] === running
      ? { ...previous, [runId]: { runId, version, busy: false, settled, keys, failure } }
      : previous);
    onApprovalRefresh?.(runId);
  }

  return { remaining, canApply, busy: current?.busy ?? false, settled: current?.settled, error, apply };
}

function PolicyApplyEffects({ ids, decisions, locale }: {
  ids: readonly string[];
  decisions: readonly OpenDecision[] | undefined;
  locale: Locale;
}) {
  const kinds = new Set(decisions?.filter(({ decision_id }) => ids.includes(decision_id)).map(({ decision_kind }) => decision_kind));
  return kinds.size > 0 ? (
    <ul className="context-drawer__rows">
      {[...kinds].map((kind) => <li key={kind}>{kind === 'plan_signoff'
        ? MESSAGES[locale].guided.decision.planSignoff.effect : MESSAGES[locale].approvalPolicy.effects[kind]}</li>)}
    </ul>
  ) : null;
}

function text(value: unknown, fallback = ''): string {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : fallback;
}

function count(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : 0;
}

/** The battle report and the model prices; both open as dialogs over the workbench. */
function RunReportActions({ client, runId, locale, onToast, onOpenPricing }: {
  client: Pick<BatonApiClient, 'getRunReport' | 'getPricing' | 'syncPricing' | 'saveCustomPricing'>;
  runId: string;
  locale: Locale;
  onToast: ReportToast;
  onOpenPricing?: () => void;
}) {
  const messages = MESSAGES[locale];
  const reports = useBattleReport(client, locale, onToast);
  return (
    <>
      <button type="button" className="context-drawer__button context-drawer__button--quiet" aria-haspopup="dialog" disabled={reports.loading}
        onClick={() => void reports.show(runId)}>{messages.guided.signOff.battleReport}</button>
      <button type="button" className="context-drawer__button context-drawer__button--quiet" aria-haspopup="dialog"
        onClick={onOpenPricing}>{messages.pricing.openButton}</button>
      {reports.report ? (
        <BattleReportModal report={reports.report} locale={locale} onClose={reports.close} onToast={onToast} />
      ) : null}
    </>
  );
}

export interface RunOverviewPanelProps extends DrawerApprovalProps {
  onOpenPricing?: () => void;
  onExportCase?: (runId: string) => void;
  snapshot: RunSnapshot;
  view: LiveRunGraphView;
  locale: Locale;
  /** The ticking clock of an active run (seconds, server time). */
  liveNowSec?: number;
  primaryAction?: boolean;
  /** Pause and resume; without them the panel offers neither. */
  controls?: { busy: boolean; synced: boolean; changeRun(runId: string, action: 'pause' | 'resume'): void };
  /** Given only while the workbench's stop and replan flow allows stopping this run. */
  onStop?: () => void;
  /** The battle report and the model prices are offered when all their calls exist. */
  client?: RunOverviewClient;
  onToast?: ReportToast;
  history?: { runs: readonly RunListItem[]; onSelect(runId: string): void };
  /** A task row selects that task on the graph, as a click on its node does. */
  onSelectTask?: (taskId: string) => void;
  /** The latest project defaults, used to state the allowance a resume grants. */
  projectLimits?: RunLimits | null;
}

/** The run history: choosing a run opens it. In Build it sits in the run overview, elsewhere in the top row. */
export function RunHistorySelect({ runs, value, locale, onSelect, current }: {
  runs: readonly RunListItem[]; value: string; locale: Locale; onSelect(runId: string): void;
  current?: { status?: string; passed?: number; total?: number; elapsed?: string; archived?: boolean };
}) {
  const inspector = MESSAGES[locale].inspector;
  return (
    <label className="context-drawer__field">
      <span className="context-drawer__label">{inspector.runHistoryLabel}</span>
      <select onMouseDown={closeAllOverlays} onFocus={closeAllOverlays} className="context-drawer__select" value={value} onChange={(event) => onSelect(event.currentTarget.value)}>
        {/* No run is shown yet (Blueprint): an empty choice, so that picking any run is a change. */}
        {runs.some((item) => item.id === value) ? null : <option value="">-</option>}
        {runs.map((item) => {
          // The header already names the shown run, so a choice says when it started; the full ID is on hover.
          const started = item.created_at === null || item.created_at === undefined ? shortRunId(item.id)
            : new Date(item.created_at * 1000).toLocaleString(locale, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
          const shown = item.id === value ? current : undefined;
          const status = shown?.status || item.status;
          const archived = shown?.archived ?? (item.archived_at != null);
          const base = inspector.runHistoryOption(started, inspector.runStatuses[status] ?? status,
            shown?.passed ?? item.passed_tasks, shown?.total ?? item.total_tasks,
            shown?.elapsed ?? formatDurationSec(item.elapsed_sec, locale));
          return (
            <option key={item.id} value={item.id} title={item.id}>
              {archived ? `${base} · ${MESSAGES[locale].guided.inbox.archived}` : base}
            </option>
          );
        })}
      </select>
    </label>
  );
}

interface PolicyDraft {
  runId: string;
  gates: readonly ApprovalGate[];
  expectedVersion: number;
  key?: string;
  error?: string;
}

/** Keep the same switch available while either the overview or a pending run decision owns the drawer. */
function useDrawerApprovalPolicy({
  runId, locale, snapshotPolicy, snapshotDecisions, newlyExemptDecisionIds,
  canEdit, waiting, disabled, client, onPolicyUpdated, onApprovalRefresh,
}: DrawerApprovalProps & {
  runId: string;
  locale: Locale;
  snapshotPolicy?: ApprovalPolicySnapshot | null;
  snapshotDecisions?: readonly OpenDecision[];
  canEdit: boolean;
  waiting: boolean;
  disabled: boolean;
  client?: RunApprovalClient;
}) {
  const copy = MESSAGES[locale].approvalPolicy;
  const editorId = useId();
  const [update, setUpdate] = useState<{
    runId: string;
    policy: ApprovalPolicySnapshot | null;
    openDecisions?: readonly OpenDecision[];
    exemptIds?: readonly string[];
  }>();
  const [policyDraft, setPolicyDraft] = useState<PolicyDraft>();
  const [savingRunId, setSavingRunId] = useState<string | null>(null);
  const savePendingRuns = useRef(new Set<string>());
  const latestRunIdRef = useRef(runId);
  latestRunIdRef.current = runId;
  const changeButton = useRef<HTMLButtonElement>(null);
  const restoreChangeFocus = useRef<string | null>(null);

  const snapshotVersion = snapshotPolicy?.version ?? 0;
  const localVersion = update?.policy?.version ?? 0;
  const localUpdate = update?.runId === runId && localVersion >= snapshotVersion ? update : undefined;
  const policy = localUpdate ? localUpdate.policy : snapshotPolicy;
  const version = policy === null ? 0 : policy?.version;
  const openDecisions = (localUpdate && localVersion > snapshotVersion ? localUpdate.openDecisions : snapshotDecisions)
    ?? localUpdate?.openDecisions;
  const reportedExemptions = (version === snapshotVersion ? newlyExemptDecisionIds : undefined)
    ?? localUpdate?.exemptIds ?? EMPTY_DECISION_IDS;
  const exemptions = waiting ? reportedExemptions.filter((id) =>
    !openDecisions || openDecisions.some(({ decision_id }) => decision_id === id)) : EMPTY_DECISION_IDS;
  const application = usePolicyApply(runId, version, exemptions, locale, client, onApprovalRefresh);
  const saving = savingRunId === runId;
  const blocked = disabled || saving || application.busy;
  const canSwitch = canEdit && version !== undefined && Boolean(client?.updateRunApprovalPolicy);
  const draft = policyDraft?.runId === runId ? policyDraft : undefined;

  useEffect(() => {
    if (restoreChangeFocus.current === null) return;
    if (restoreChangeFocus.current !== runId) {
      restoreChangeFocus.current = null;
      return;
    }
    if (draft || blocked) return;
    restoreChangeFocus.current = null;
    changeButton.current?.focus();
  }, [runId, draft, blocked]);

  function toggleEditor() {
    if (!canSwitch || blocked || version === undefined) return;
    setPolicyDraft(draft ? undefined : { runId, gates: policy?.gates ?? gatesForPreset('step_by_step'), expectedVersion: version });
  }

  async function savePolicy() {
    if (!client?.updateRunApprovalPolicy || !draft || !canSwitch || blocked || savePendingRuns.current.has(runId)) return;
    const request: UpdateRunApprovalPolicyRequest = {
      gates: draft.gates,
      expected_policy_version: draft.expectedVersion,
      idempotency_key: draft.key ?? newIdempotencyKey('run-policy'),
    };
    savePendingRuns.current.add(runId);
    setSavingRunId(runId);
    setPolicyDraft({ ...draft, key: request.idempotency_key, error: undefined });
    let result: UpdateRunApprovalPolicyResult;
    try {
      result = await client.updateRunApprovalPolicy(runId, request);
    } catch (failure) {
      if (isConflict(failure)) {
        const latest = failure.code === 'RUN_STATE_CONFLICT' ? failure.data as RunApprovalState : undefined;
        if (latestRunIdRef.current === runId) {
          if (latest?.approval_policy !== undefined) {
            setUpdate({ runId, policy: latest.approval_policy, openDecisions: latest.open_decisions });
          }
          setPolicyDraft({
            ...draft,
            expectedVersion: Math.max(version ?? 0, failure.data?.policy_version ?? latest?.approval_policy?.version ?? 0),
            key: undefined,
            error: copy.decisionChanged,
          });
        }
        onApprovalRefresh?.(runId);
      } else if (latestRunIdRef.current === runId) {
        setPolicyDraft({ ...draft, key: request.idempotency_key, error: failureText(failure, copy.saveFailed) });
      }
      return;
    } finally {
      savePendingRuns.current.delete(runId);
      setSavingRunId((prev) => (prev === runId ? null : prev));
    }
    if (latestRunIdRef.current === runId) {
      setUpdate({ runId, policy: result, openDecisions: result.open_decisions, exemptIds: result.newly_exempt_decision_ids });
      restoreChangeFocus.current = runId;
      setPolicyDraft((prev) => (prev?.runId === runId ? undefined : prev));
    }
    onPolicyUpdated?.(runId, result);
  }

  const editor = policy !== undefined ? (
    <section className="context-drawer__policy" aria-label={copy.runTitle}>
      <p className="context-drawer__policy-summary">
        {policy ? (
          <>
            <strong data-field="approval-preset">{copy.presets[policy.preset]}</strong>
            <span className="context-drawer__label" data-field="approval-version">{copy.version(policy.version)}</span>
          </>
        ) : <span className="context-drawer__label">{copy.unavailable}</span>}
      </p>
      {canSwitch ? (
        <button ref={changeButton} type="button" className="context-drawer__button" aria-expanded={Boolean(draft)}
          aria-controls={draft ? editorId : undefined} disabled={blocked} onClick={toggleEditor}>
          {copy.changeForRun}
        </button>
      ) : null}
      {draft && canSwitch ? (
        <div className="context-drawer__policy-editor" id={editorId}>
          <ApprovalPolicyPicker gates={draft.gates} scope="run" disabled={blocked}
            onChange={(gates) => setPolicyDraft({ ...draft, gates, key: undefined, error: undefined })} />
          {draft.error ? <p className="context-drawer__policy-error" role="alert">{draft.error}</p> : null}
          <button type="button" className="context-drawer__button" disabled={blocked} onClick={savePolicy}>{copy.save}</button>
        </div>
      ) : null}
    </section>
  ) : null;
  return { editor, version, openDecisions, blocked, application };
}

/** The task form owns its submit button. This editor changes the run baseline in place. */
export function TaskDecisionPolicyEditor({ runId, locale, policy, decisions, disabled, client, onPolicyUpdated, onApprovalRefresh }:
  DrawerApprovalProps & {
    runId: string;
    locale: Locale;
    policy?: ApprovalPolicySnapshot | null;
    decisions?: readonly OpenDecision[];
    disabled: boolean;
    client: RunApprovalClient;
  }) {
  const { editor } = useDrawerApprovalPolicy({
    runId, locale, client, snapshotPolicy: policy, snapshotDecisions: decisions,
    canEdit: true, waiting: false, disabled, onPolicyUpdated, onApprovalRefresh,
  });
  return editor ? <div className="context-drawer__upper">{editor}</div> : null;
}

/** Nothing selected and nothing to decide: how the run is doing, which step is working and what can be done now. */
export function RunOverviewPanel({
  snapshot, view, locale, liveNowSec, controls, onStop, client, onToast, history, onSelectTask, onExportCase,
  onOpenPricing, projectLimits, primaryAction = false, newlyExemptDecisionIds, onPolicyUpdated, onApprovalRefresh,
}: RunOverviewPanelProps) {
  const messages = MESSAGES[locale];
  const inspector = messages.inspector;
  const copy = messages.guided.relay;
  const limitsCopy = messages.guided.limits;
  const approvalCopy = messages.approvalPolicy;
  const runId = text(snapshot.run?.id);
  const status = typeof snapshot.run?.status === 'string' ? snapshot.run.status : '';
  const isArchived = isRunArchived(snapshot.run, history?.runs);
  const done = snapshot.tasks.filter((task) => task.status === 'PASSED').length;
  const working = view.graph.nodes.filter((node) => view.nodeStates[node.id] === 'active').map((node) => node.label);
  const telemetry = snapshot.telemetry ?? null;
  const serverNow = telemetry?.server_now;
  // The telemetry already counts up to server_now, so the clock adds only the time since then.
  const isActive = isRunStatusActive(status) && Number.isFinite(serverNow);
  const hasActiveQuotas = activeProviderQuotas(snapshot.quotas, Math.floor(Date.now() / 1000)).length > 0;
  const fallbackNow = useLiveClock(liveNowSec === undefined && (isActive || hasActiveQuotas), serverNow);
  const now = liveNowSec ?? fallbackNow;
  const elapsed = computeLiveSeconds(telemetry?.elapsed_sec ?? 0, serverNow, isActive, now);
  const elapsedLabel = formatDurationSec(elapsed, locale, isActive);
  const billing = telemetry?.billing && (telemetry.billing.has_exact_billing === true || (telemetry.billing.total_calls ?? 0) > 0)
    ? telemetry.billing : null;
  const coverage = usageCoverage(billing, locale);
  const attention = telemetry?.attention;
  const attentionDetail = attention ? cleanHumanPrompt(attention.message.trim()) || messages.attention.fallbackDetails[attention.category] : '';
  const limitRows = limitUsageRows(telemetry?.limit_state, locale);
  const limitPause = status === 'PAUSED' ? telemetry?.limit_state?.limit_pause ?? null : null;
  const limitNotice = limitPause ? limitPauseNotice(limitPause, locale) ?? limitPause.message : null;
  const models = telemetry?.models ?? [];
  const modelTimings = models.map((item) => {
    const active = isActive && Number.isFinite(item.active_started_at);
    const elapsedPerCall = computeLiveSeconds(0, serverNow, active, now);
    return { active, durationSec: item.duration_sec + elapsedPerCall * (item.active_calls ?? 1) };
  });
  const modelLiveTotal = modelTimings.reduce((sum, { durationSec }) => sum + durationSec, 0);
  const pauseOrResume = !isArchived && controls && runId && (status === 'RUNNING' || status === 'PAUSED') ? controls : null;
  const reportClient = hasRunReportClient(client) ? client : null;
  const waiting = !isArchived && status === 'WAITING_HUMAN';
  const { editor, openDecisions, blocked: approvalBusy, application } = useDrawerApprovalPolicy({
    runId, locale, client, snapshotPolicy: snapshot.approval_policy, snapshotDecisions: snapshot.open_decisions,
    canEdit: Boolean(!isArchived && runId && (waiting || isRunStatusActive(status) || status === 'PENDING' || status === 'PAUSED')),
    disabled: Boolean(controls && (controls.busy || !controls.synced)), waiting,
    newlyExemptDecisionIds, onPolicyUpdated, onApprovalRefresh,
  });
  const overviewEvents = useOverviewEvents(runId, snapshot.events, client);
  const openDeferrals = useMemo(() => overviewEvents && openDeferralCount(overviewEvents), [overviewEvents]);
  const showApply = application.remaining.length > 0;
  // Pausing, the report and the export are always at hand but never the next thing to do.
  const primaryTarget = !primaryAction ? null : showApply ? 'apply' : status === 'PAUSED' ? 'control' : null;

  return (
    <>
      <div className="context-drawer__upper">
        <p className="context-drawer__status-row">
          <span className="context-drawer__badge" data-field="status-badge" data-status={status}>
            {inspector.runStatuses[status] ?? (status || copy.unknown)}
          </span>
          <span data-field="elapsed">{inspector.totalElapsed(elapsedLabel)}</span>
        </p>
        <p data-field="tasks-done"><RollingNumber>{copy.overview.tasksDone(done, snapshot.tasks.length)}</RollingNumber></p>
        {snapshot.tasks.length > 0 ? (
          <div className="relay-track" aria-hidden="true">
            {snapshot.tasks.map((task, index) => <span key={text(task.id) || index} data-state={mapRunStatusToExecutionState(task.status)} />)}
          </div>
        ) : null}
        <p data-field="run-status">{copy.overview.statuses[status] ?? copy.overview.statusOther(status || copy.unknown)}</p>
        <p data-field="cost">
          <RollingNumber>{inspector.billingTotalCost(formatReportedUsd(billing?.total_cost_usd, locale))}</RollingNumber>{coverage && ` · ${coverage}`}
        </p>
        {limitRows.length > 0 ? (
          <ul data-field="limit-usage" className="context-drawer__rows">
            {limitRows.map((row) => (
              <li key={row.key} data-limit={row.key}>
                {row.text}{row.unreported ? ` · ${row.unreported}` : ''}
              </li>
            ))}
          </ul>
        ) : null}
        {limitPause && limitNotice ? (
          <p data-field="attention" data-limit-pause={limitPause.limit}
            className="context-drawer__attention context-drawer__attention--limit">
            <Badge variant="waiting">{limitsCopy.badge}</Badge> {limitNotice}
          </p>
        ) : attention ? (
          <p data-field="attention" className="context-drawer__attention" title={attentionDetail}>
            <strong>{messages.attention.badges[attention.category]}</strong>{' · '}
            <MarkdownInline text={attentionDetail} locale={locale} disableLinks />
          </p>
        ) : null}
        <p data-field="holder">{working.length
          ? copy.overview.holder(working.join(locale === 'zh' ? '、' : ', ')) : copy.overview.noHolder}</p>
        {openDeferrals !== undefined ? (
          <p className="context-drawer__deferrals" data-field="open-deferrals">{approvalCopy.openDeferrals(openDeferrals)}</p>
        ) : null}
        {editor}
        {showApply ? <PolicyApplyEffects ids={application.remaining} decisions={openDecisions} locale={locale} /> : null}
        {application.error ? <p className="context-drawer__policy-error" role="alert">{application.error}</p> : null}
        {pauseOrResume || onStop || (onExportCase && runId) || (reportClient && onToast) || showApply ? (
          <div className="context-drawer__actions">
            {showApply ? (
              <button type="button" className="context-drawer__button context-drawer__button--primary"
                disabled={approvalBusy || !application.canApply} data-primary={primaryTarget === 'apply' ? 'true' : undefined}
                onClick={() => void application.apply()}>
                {approvalCopy.applyPolicyAndContinue(application.remaining.length)}
              </button>
            ) : null}
            {pauseOrResume ? (
              <button type="button" className="context-drawer__button" disabled={approvalBusy}
                data-primary={primaryTarget === 'control' ? 'true' : undefined}
                onClick={() => pauseOrResume.changeRun(runId, status === 'RUNNING' ? 'pause' : 'resume')}>
                {status === 'RUNNING'
                  ? copy.overview.pauseRun
                  : limitPause && isRunLimitKey(limitPause.limit)
                    ? resumeAllowanceLabel(limitPause, projectLimits, locale)
                    : copy.overview.resumeRun}
              </button>
            ) : null}
            {onStop ? (
              <button type="button" className="context-drawer__button" disabled={approvalBusy}
                onClick={onStop}>{copy.overview.stopRun}</button>
            ) : null}
            {onExportCase && runId && (
              <button type="button" className="context-drawer__button context-drawer__button--quiet" onClick={() => onExportCase(runId)}>
                {copy.overview.exportCase}
              </button>
            )}
            {reportClient && onToast ? (
              <RunReportActions key={`${text(snapshot.run?.repo_path)}:${runId}`} onOpenPricing={onOpenPricing}
                client={reportClient} runId={runId} locale={locale} onToast={onToast} />
            ) : null}
          </div>
        ) : null}
        {history && history.runs.length > 0 ? (
          <RunHistorySelect runs={history.runs} value={runId} locale={locale} onSelect={history.onSelect}
            current={{ status, archived: isArchived, passed: done, total: snapshot.tasks.length, elapsed: telemetry ? elapsedLabel : undefined }} />
        ) : null}
      </div>
      <QuotaStatusSection locale={locale} quotas={snapshot.quotas} nowSec={now} />
      <RunPlanCheck key={runId} events={overviewEvents ?? snapshot.events} historyPending={!overviewEvents} locale={locale} />
      <DrawerDetails panel="overview" locale={locale}>
        {telemetry && telemetry.stages.length > 0 ? (
          <section className="context-drawer__section" data-field="stage-timing">
            <h3>{inspector.stageTimingTitle}</h3>
            <ul className="context-drawer__rows">
              {telemetry.stages.map((stage) => {
                const label = stage.kind === 'planning' ? inspector.planningStageLabel
                  : stage.kind === 'panel' ? inspector.panelStageLabel : `${stage.id} · ${stage.title}`;
                const stageActive = isActive && stage.is_active === true;
                const progress = stage.total_tasks > 0 ? `${stage.passed_tasks}/${stage.total_tasks}` : '';
                return (
                  <li key={stage.id} className="context-drawer__row">
                    <span className="context-drawer__row-main">
                      <strong>{label}</strong>
                      <span className="context-drawer__label">
                        {[inspector.runStatuses[stage.status] ?? stage.status, progress].filter(Boolean).join(' · ')}
                      </span>
                    </span>
                    <span className="context-drawer__row-value">
                      {formatDurationSec(computeLiveSeconds(stage.wall_sec, serverNow, stageActive, now), locale, stageActive)}
                      {stageActive ? <span className="context-drawer__live">{messages.liveClock.live}</span> : null}
                    </span>
                  </li>
                );
              })}
            </ul>
          </section>
        ) : null}
        {models.length > 0 ? (
          <section className="context-drawer__section" data-field="model-runtime">
            <h3>{inspector.modelRuntimeTitle}</h3>
            {billing?.has_exact_billing ? (
              <p className="context-drawer__label">{inspector.billingTokens(formatTokenCount(billing.total_prompt_tokens, locale),
                formatTokenCount(billing.total_completion_tokens, locale), formatTokenCount(billing.total_cached_tokens, locale))}</p>
            ) : null}
            <ul className="context-drawer__rows">
              {models.map((item, index) => {
                const { active, durationSec } = modelTimings[index];
                const average = active && item.calls > 0 ? durationSec / item.calls : item.avg_sec;
                // The server's share is of the total model time; recount it once active models have moved on.
                const share = isActive ? (modelLiveTotal > 0 ? (durationSec / modelLiveTotal) * 100 : 0) : count(item.share_pct);
                return (
                  <li key={item.actor} className="context-drawer__row">
                    <span className="context-drawer__row-main">
                      <strong>{formatProviderModel(item.display_provider || item.provider, item.model)}</strong>
                      <span className="context-drawer__label">{translateRole(item.role, locale)}</span>
                      <span className="context-drawer__label">
                        {`${inspector.callCount(item.calls)} · ${inspector.avgDuration(formatDurationSec(average, locale))} · ${share.toFixed(1)}%`}
                      </span>
                      {billing ? (
                        <span className="context-drawer__label">
                          {item.prompt_tokens || item.completion_tokens ? `${inspector.billingPerModel(
                            formatTokenCount(item.prompt_tokens, locale), formatTokenCount(item.completion_tokens, locale))} · ` : ''}
                          <span>{formatReportedUsd(item.cost_usd, locale)}</span>
                        </span>
                      ) : null}
                    </span>
                    <span className="context-drawer__row-value">
                      {`${formatDurationSec(durationSec, locale, active)}${item.estimated ? ` (${inspector.estimatedTag})` : ''}`}
                    </span>
                  </li>
                );
              })}
            </ul>
          </section>
        ) : null}
        <section className="context-drawer__section" data-field="tasks">
          <h3>{inspector.tasksAria}</h3>
          {snapshot.tasks.length ? (
            <ul className="context-drawer__rows">
              {snapshot.tasks.map((task, index) => {
                const taskId = text(task.id, `task-${index}`);
                const taskStatus = text(task.status);
                const role = text(task.current_role ?? task.assignee_role);
                const domain = taskDomain(task);
                const domainLabel = domain ? MESSAGES[locale].guided.m3.lineup.sceneMode.domains[domain] : '';
                const timing = telemetry?.task_timings?.[taskId];
                const taskActive = isActive && timing?.is_active === true && Number.isFinite(timing.started_at);
                const seconds = timing ? computeLiveSeconds(timing.duration_sec, serverNow, taskActive, now) : count(task.duration_sec);
                return (
                  <li key={taskId}>
                    <button type="button" className="context-drawer__task" data-task={taskId}
                      onClick={onSelectTask ? () => onSelectTask(taskId) : undefined}>
                      <span className="context-drawer__row-main">
                        <strong>{taskId} <MarkdownInline text={text(task.title)} locale={locale} disableLinks /></strong>
                        <span className="context-drawer__label">
                          {[inspector.runStatuses[taskStatus] ?? taskStatus, task.tier ? translateTier(text(task.tier), locale) : '',
                            role ? translateRole(role, locale) : '', domainLabel].filter(Boolean).join(' · ')}
                        </span>
                      </span>
                      <span className="context-drawer__row-value">{formatDurationSec(seconds, locale, taskActive)}</span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ) : <p className="context-drawer__label">{inspector.noTasks}</p>}
        </section>
        <dl className="context-drawer__facts">
          <dt>{copy.overview.runStatus}</dt>
          <dd>{status || copy.unknown}</dd>
        </dl>
      </DrawerDetails>
    </>
  );
}

export type RunDecisionOptions = Required<Pick<ResolveRunRequest, 'decision_id' | 'expected_policy_version' | 'idempotency_key'>>
  & Pick<ResolveRunRequest, 'auto_approve_same_kind'>;

export interface RunDecisionPanelProps extends DrawerApprovalProps {
  runId: string;
  question: string;
  milestoneId: string | null;
  locale: Locale;
  busy: boolean;
  /** While the shown snapshot is not the synced one. */
  disabled?: boolean;
  primary?: boolean;
  /** The decision kind drives the same-kind checkbox; only adjustable policy gates show it. */
  decisionKind?: DecisionKind | null;
  /** The open record this panel answers, when the snapshot names it. */
  decisionId?: string | null;
  approvalPolicy?: ApprovalPolicySnapshot | null;
  openDecisions?: readonly OpenDecision[];
  /** The snapshot's blocked counts by decision ID; the panel shows the one of its own decision. */
  decisionBlocking?: Readonly<Record<string, BlockedScope>>;
  /** Forward the supplied guards to resolveRun and return true once the server accepts the answer. */
  onDecide(runId: string, action: 'approve' | 'reject', note: string, options?: RunDecisionOptions): Promise<boolean>;
  client?: RunApprovalClient;
}

export interface FailedRunDecisionPanelProps {
  onOpenRecovery?: () => void;
  advanced?: boolean;
  runId: string;
  detail: string | null;
  locale: Locale;
  busy: boolean;
  disabled?: boolean;
  primary?: boolean;
  onRetry(runId: string): void;
  /** Supply only when the run can be stopped for replan. */
  onStopAndReplan?: () => void;
  onLater(): void;
  /** Reads and acts on the run's failure diagnosis; without it the panel offers retry, replan and later only. */
  diagnosis?: FailureDiagnosisBinding;
  /** The run's repair state (`useRepairSummary`); on a repair-contract run retry and hand-back act per task. */
  repair?: RepairFailureSummary | null;
}

/** A FAILED run asks what to do next; its failure diagnosis decides which action leads. */
export function FailedRunDecisionPanel({
  runId, detail, locale, busy, disabled = false, primary = true, onOpenRecovery, advanced, onRetry, onStopAndReplan, onLater, diagnosis, repair,
}: FailedRunDecisionPanelProps) {
  const copy = MESSAGES[locale].guided.m3.failed;
  const blocked = busy || disabled;
  if (onOpenRecovery) return (
    <div className="run-decision" data-run={runId} data-failed="true">
      <h2 className="context-drawer__title">{copy.decisionTitle(shortRunId(runId))}</h2>
      <div className="context-drawer__actions">
        <button className="context-drawer__button" data-primary={primary ? 'true' : undefined} aria-haspopup="dialog"
          disabled={blocked} onClick={onOpenRecovery}>{recoveryCopy[locale].title}</button>
        <button className="context-drawer__button" onClick={onLater}>{recoveryCopy[locale].later}</button>
      </div>
      <p className="run-decision__question" data-tone="failed">{detail?.trim() || copy.noDetails}</p>
    </div>
  );
  return (
    <div className="run-decision" data-run={runId} data-failed="true">
      <header className="context-drawer__head">
        <h2 className="context-drawer__title">{copy.decisionTitle(shortRunId(runId))}</h2>
      </header>
      <div className="context-drawer__upper">
        {/* The decision leads: the raw output below repeats the failure banner and would push it out of view. */}
        <FailureDiagnosisSummary runId={runId} shortId={shortRunId(runId)} locale={locale} blocked={blocked}
          primary={primary} advanced={advanced} binding={diagnosis} onRetry={() => onRetry(runId)} onStopAndReplan={onStopAndReplan}
          onLater={onLater} />
        <FailureRecoverySection key={runId} runId={runId} locale={locale} blocked={blocked} diagnosis={diagnosis}
          repair={repair} />
        <p className="context-drawer__hint">{copy.retryHint}</p>
        {onStopAndReplan ? <p className="context-drawer__hint">{copy.replanHint}</p> : null}
        <p className="run-decision__question" data-tone="failed">{detail?.trim() || copy.noDetails}</p>
      </div>
    </div>
  );
}

/** A decision of the whole run that names no task, for example a milestone review asking to change the plan. */
export function RunDecisionPanel({
  runId, question, milestoneId, locale, busy, disabled = false, primary = true,
  decisionKind, decisionId, approvalPolicy, newlyExemptDecisionIds, openDecisions, decisionBlocking,
  onDecide, client, onPolicyUpdated, onApprovalRefresh,
}: RunDecisionPanelProps) {
  const messages = MESSAGES[locale];
  const copy = messages.guided.relay;
  const approvalCopy = messages.approvalPolicy;
  const noteId = useId();
  const draftKey = `${runId}|${decisionId ?? ''}`;
  const activeDraftKey = useRef(draftKey);
  activeDraftKey.current = draftKey;
  const [draft, setDraft] = useState<{ key: string; note: string; sameKindVersion?: number }>();
  const { note, sameKindVersion } = draft?.key === draftKey ? draft : { note: '', sameKindVersion: undefined };
  const [submittingKeys, setSubmittingKeys] = useState<ReadonlySet<string>>(() => new Set());
  const submitting = submittingKeys.has(draftKey);
  const [decisionErrorState, setDecisionErrorState] = useState<{ key: string; message: string }>();
  const decisionError = decisionErrorState?.key === draftKey ? decisionErrorState.message : undefined;
  const submitPendingKeys = useRef(new Set<string>());
  const lastSubmission = useRef<{ signature: string; key: string }>(undefined);
  const { editor, application, version, blocked, openDecisions: currentDecisions } = useDrawerApprovalPolicy({
    runId, locale, client, snapshotPolicy: approvalPolicy, snapshotDecisions: openDecisions,
    canEdit: true, waiting: true, disabled: busy || disabled || submitting,
    newlyExemptDecisionIds, onPolicyUpdated, onApprovalRefresh,
  });
  const currentDecision = currentDecisions?.find(({ decision_id }) => decision_id === decisionId);
  const decisionBlocked = blocked || Boolean(decisionId
    && (application.settled?.has(decisionId) || (currentDecisions && !currentDecision)));
  const kind = currentDecision?.decision_kind ?? decisionKind;
  // The stop after planning is a launch option, not an approval gate: its own copy and no policy editor.
  const planSignoff = kind === 'plan_signoff' ? messages.guided.decision.planSignoff : null;
  const expectedVersion = version ?? 0;
  const sameKind = sameKindVersion === expectedVersion;
  const showSameKind = Boolean(decisionId) && isPolicyGateKind(kind);
  const showApply = application.remaining.length > 0;
  const holdsUp = formatBlockedScope(decisionId ? decisionBlocking?.[decisionId] : undefined, locale);

  async function decide(action: 'approve' | 'reject') {
    const reqKey = draftKey;
    if (decisionBlocked || submitPendingKeys.current.has(reqKey)) return;
    submitPendingKeys.current.add(reqKey);
    setSubmittingKeys((prev) => {
      const next = new Set(prev);
      next.add(reqKey);
      return next;
    });
    setDecisionErrorState((prev) => (prev?.key === reqKey ? undefined : prev));
    let reqSignature: string | undefined;
    try {
      let accepted: boolean;
      if (decisionId) {
        const options = {
          decision_id: decisionId,
          expected_policy_version: expectedVersion,
          ...(action === 'approve' && showSameKind && sameKind ? { auto_approve_same_kind: true } : {}),
        };
        const signature = JSON.stringify([runId, action, note, options]);
        reqSignature = signature;
        if (lastSubmission.current?.signature !== signature) {
          lastSubmission.current = { signature, key: newIdempotencyKey('run-decision') };
        }
        accepted = await onDecide(runId, action, note, { ...options, idempotency_key: lastSubmission.current.key });
      } else {
        accepted = await onDecide(runId, action, note);
      }
      if (accepted) {
        if (!reqSignature || lastSubmission.current?.signature === reqSignature) lastSubmission.current = undefined;
        setDraft((prev) => (prev?.key === reqKey ? undefined : prev));
      }
    } catch (failure) {
      const changed = isConflict(failure);
      if (activeDraftKey.current === reqKey) {
        setDecisionErrorState({
          key: reqKey,
          message: changed ? approvalCopy.decisionChanged : failureText(failure, approvalCopy.decisionChanged),
        });
      }
      if (changed) onApprovalRefresh?.(runId);
    } finally {
      submitPendingKeys.current.delete(reqKey);
      setSubmittingKeys((prev) => {
        if (!prev.has(reqKey)) return prev;
        const next = new Set(prev);
        next.delete(reqKey);
        return next;
      });
    }
  }

  return (
    <div className="run-decision" data-run={runId} data-decision-kind={kind ?? undefined}>
      <header className="context-drawer__head">
        <h2 className="context-drawer__title">{planSignoff ? planSignoff.title : copy.runDecisionTitle(shortRunId(runId))}</h2>
      </header>
      <div className="context-drawer__upper">
        {milestoneId ? <p>{copy.runDecisionMilestone(milestoneId)}</p> : null}
        {question ? (
          <MarkdownAuto
            className="run-decision__question"
            text={cleanHumanPrompt(question)}
            locale={locale}
            termLocale={locale}
          />
        ) : null}
        {holdsUp ? <p className="run-decision__blocked" data-field="blocked">{holdsUp}</p> : null}
        <p className="context-drawer__hint">{planSignoff ? planSignoff.hint : copy.runDecisionHint}</p>
        <label className="context-drawer__label" htmlFor={noteId}>{messages.inspector.decisionNote}</label>
        <textarea id={noteId} className="run-decision__note" rows={3} value={note} disabled={decisionBlocked}
          onChange={(event) => setDraft({ key: draftKey, note: event.currentTarget.value, sameKindVersion })} />
        {showSameKind && !showApply ? (
          <label className="context-drawer__check">
            <input type="checkbox" checked={sameKind} disabled={decisionBlocked}
              onChange={(event) => setDraft({ key: draftKey, note,
                sameKindVersion: event.currentTarget.checked ? expectedVersion : undefined })} />
            <span>{approvalCopy.autoApproveSameKind}</span>
          </label>
        ) : null}
        {planSignoff ? null : editor}
        {showApply ? <PolicyApplyEffects ids={application.remaining} decisions={currentDecisions} locale={locale} /> : null}
        {application.error || decisionError ? (
          <p className="context-drawer__policy-error" role="alert">{application.error || decisionError}</p>
        ) : null}
        <div className="context-drawer__actions">
          <button type="button" className="context-drawer__button context-drawer__button--primary"
            disabled={showApply ? blocked || !application.canApply : decisionBlocked} data-primary={primary ? 'true' : undefined}
            onClick={() => showApply ? application.apply(decisionId ? { decisionId, text: note } : undefined) : decide('approve')}>
            {showApply ? approvalCopy.applyPolicyAndContinue(application.remaining.length)
              : planSignoff ? planSignoff.approve : copy.approveRun}
          </button>
          <button type="button" className="context-drawer__button" disabled={decisionBlocked}
            onClick={() => decide('reject')}>{planSignoff ? planSignoff.reject : copy.rejectRun}</button>
        </div>
      </div>
    </div>
  );
}
