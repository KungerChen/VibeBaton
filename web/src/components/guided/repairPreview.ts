import { useEffect, useReducer, useRef, useState } from 'react';
import type {
  ModelCatalogResponse, RepairLaunchConfirmation, RepairPreviewRequest, RepairPreviewResponse, RepairSlot, RepairSnapshot,
  RepairTarget, SceneTable, WorkflowLineup,
} from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { translateRole } from '../../i18n/presets';
import { sameWorkspace, type WorkspaceIdentity } from '../../lib/workspaceEvents';

/** What one preview is computed from. Any change makes an earlier response and its authorization stale. */
export interface RepairPreviewInput {
  workspace: WorkspaceIdentity | null;
  lineup: WorkflowLineup;
  scenes?: SceneTable;
  allow: boolean;
}

export type RepairPreviewFetch = (body: RepairPreviewRequest, signal: AbortSignal) => Promise<RepairPreviewResponse>;

export type RepairPreviewState =
  | { status: 'idle' }
  | { status: 'loading'; key: string; seq: number; snapshot?: RepairSnapshot }
  | { status: 'ready'; key: string; seq: number; snapshot: RepairSnapshot }
  | { status: 'failed'; key: string; seq: number };

export type RepairPreviewAction =
  | { type: 'reset' }
  | { type: 'request'; key: string; seq: number }
  /** Also used for the new preview a 409 `REPAIR_PLAN_CHANGED` returns. */
  | { type: 'loaded'; key: string; seq: number; snapshot: RepairSnapshot }
  | { type: 'failed'; key: string; seq: number };

function stable(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(stable);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map((key) => [key, stable((value as Record<string, unknown>)[key])]));
  }
  return value;
}

export function repairPreviewKey(input: RepairPreviewInput): string {
  return JSON.stringify(stable([input.workspace?.path ?? null, input.workspace?.generation ?? null,
    input.lineup, input.scenes ?? null, input.allow]));
}

export function repairPreviewBody(input: RepairPreviewInput): RepairPreviewRequest {
  return { lineup: input.lineup, ...(input.scenes ? { scenes: input.scenes } : {}),
    allow_repair_effort_step_up: input.allow };
}

/** A response for another workspace or switch position is never shown or submitted. */
export function snapshotMatches(snapshot: RepairSnapshot | null | undefined, input: RepairPreviewInput): snapshot is RepairSnapshot {
  return !!snapshot && typeof snapshot === 'object' && snapshot.allow_repair_effort_step_up === input.allow
    && !!snapshot.plans && typeof snapshot.plans === 'object'
    && (input.workspace === null || sameWorkspace(snapshot.workspace ?? null, input.workspace));
}

/** Responses older than the latest request, or for another input, are dropped. */
export function repairPreviewReducer(state: RepairPreviewState, action: RepairPreviewAction): RepairPreviewState {
  switch (action.type) {
    case 'reset': return state.status === 'idle' ? state : { status: 'idle' };
    // Asked again for the same input, as after a new fallback order, the path stays on the page until the answer.
    case 'request': return { status: 'loading', key: action.key, seq: action.seq,
      snapshot: 'snapshot' in state && state.key === action.key ? state.snapshot : undefined };
    case 'loaded':
    case 'failed': {
      if (state.status === 'idle' || action.seq < state.seq || action.key !== state.key) return state;
      return action.type === 'loaded'
        ? { status: 'ready', key: action.key, seq: action.seq, snapshot: action.snapshot }
        : { status: 'failed', key: action.key, seq: action.seq };
    }
  }
}

/**
 * The repair fields a new launch sends. With the switch on, only a preview of exactly this input may be sent;
 * null means the launch must wait or the switch must be turned off. Off without a preview sends nothing, so the
 * server keeps its conservative baseline.
 */
export function repairLaunchFields(state: RepairPreviewState, key: string | null, allow: boolean): RepairLaunchConfirmation | null {
  if (state.status === 'ready' && key !== null && state.key === key) {
    return { allow_repair_effort_step_up: allow, repair_snapshot: state.snapshot };
  }
  return allow ? null : {};
}

/** Load the preview for `input` while it is non-null; a new input or `refresh` value discards older responses. */
export function useRepairPreview(fetch: RepairPreviewFetch | null | undefined, input: RepairPreviewInput | null, refresh?: unknown) {
  const [state, dispatch] = useReducer(repairPreviewReducer, { status: 'idle' });
  const [attempt, setAttempt] = useState(0);
  const seq = useRef(0);
  const key = input ? repairPreviewKey(input) : null;
  const latest = useRef(input);
  latest.current = input;
  useEffect(() => {
    const current = latest.current;
    if (!fetch || !key || !current) {
      seq.current += 1;
      dispatch({ type: 'reset' });
      return;
    }
    const id = ++seq.current;
    const controller = new AbortController();
    dispatch({ type: 'request', key, seq: id });
    fetch(repairPreviewBody(current), controller.signal).then(({ repair_snapshot: snapshot }) => {
      dispatch(snapshotMatches(snapshot, current) ? { type: 'loaded', key, seq: id, snapshot } : { type: 'failed', key, seq: id });
    }, () => dispatch({ type: 'failed', key, seq: id }));
    return () => controller.abort();
  }, [fetch, key, refresh, attempt]);
  return {
    state, key,
    retry: () => setAttempt((value) => value + 1),
    /** Show the server's new preview from a 409; false when it does not belong to the current input. */
    replace(snapshot: RepairSnapshot): boolean {
      const current = latest.current;
      if (!key || !current || !snapshotMatches(snapshot, current)) return false;
      const id = ++seq.current;
      dispatch({ type: 'request', key, seq: id });
      dispatch({ type: 'loaded', key, seq: id, snapshot });
      return true;
    },
  };
}

export const REPAIR_COPY = {
  en: {
    title: 'Repair escalation',
    switchLabel: 'Let repairs raise reasoning effort on the same model for this run',
    help: 'Your team and project settings stay as they are. Approved expert takeovers and fallbacks apply either way.',
    seat: 'Seat', start: 'Starts on', next: 'Next', highest: 'Highest', fixed: 'Fixed', fallbacks: 'Fallbacks', limit: 'Limit',
    loading: 'Loading the repair path…',
    failed: "Couldn't load the repair path. Turn the switch off to start with the current team, or try again.",
    failedOff: "Couldn't load the repair path. This run starts with the current team and won't raise effort on its own.",
    retry: 'Try again',
    changed: 'The repair path changed. Check it, then confirm again.',
    saved: 'This is the choice saved with the earlier attempt. Retrying sends it unchanged.',
    milestone: 'Milestone repair',
    handTo: 'Hand to',
    none: '—',
    stepUpOff: 'Same-model effort increase is off',
    restrictions: {
      locked: 'Locked to this model; change it by hand',
      fixed_effort: 'Effort is fixed',
      unknown_effort: "Default effort is unknown, so it won't be raised",
    },
    unavailable: (reason: string) => `Unavailable (${reason})`,
  },
  zh: {
    title: '返修升级',
    switchLabel: '本次返修允许同型号提高推理强度',
    help: '不改阵容和项目设置。已批准的专家接管和备用照常生效。',
    seat: '席位', start: '起点', next: '下一步', highest: '最高档', fixed: '固定项', fallbacks: '备用', limit: '限制',
    loading: '正在读取返修路径…',
    failed: '返修路径读取失败。关掉上面的开关可以按原阵容开始施工，也可以重试。',
    failedOff: '返修路径读取失败。本次按原阵容开始施工，不会自动提高强度。',
    retry: '重试',
    changed: '返修路径有变化，核对后再确认开始施工。',
    saved: '这是上次提交时保存的选择，重试会原样发送。',
    milestone: '里程碑返修',
    handTo: '转交',
    none: '—',
    stepUpOff: '未开启同型号提高强度',
    restrictions: {
      locked: '节点已锁定，需手动改选',
      fixed_effort: '推理强度固定',
      unknown_effort: '默认强度无法确认，不自动升档',
    },
    unavailable: (reason: string) => `暂不可用（${reason}）`,
  },
} as const;

const EFFORT_LABELS: Record<string, string> = {
  minimal: 'Minimal', low: 'Low', medium: 'Medium', high: 'High', xhigh: 'XHigh', max: 'Max', ultra: 'Ultra',
};

export interface RepairSlotRow {
  id: string;
  seat: string;
  start: string;
  next: string;
  highest: string;
  fixed: string | null;
  fallbacks: string;
  limit: string | null;
}

type Catalog = Pick<ModelCatalogResponse, 'models'>;

function targetText(target: RepairTarget, catalog: Catalog): string {
  const model = catalog.models.find((entry) => entry.id === target.model)?.label ?? target.model;
  return [model, target.effort ? EFFORT_LABELS[target.effort] ?? target.effort : ''].filter(Boolean).join(' ');
}

function slotRow(planKey: string, slot: RepairSlot, index: number, snapshot: RepairSnapshot, catalog: Catalog,
  locale: Locale): RepairSlotRow {
  const copy = REPAIR_COPY[locale];
  const role = translateRole(slot.start.role, locale);
  const upgrade = slot.upgrades[0];
  const takeover = slot.takeovers[0];
  const start = targetText(slot.start, catalog);
  const next = upgrade ? `${start} → ${targetText(upgrade.target, catalog)}`
    : takeover ? `${copy.handTo} ${translateRole(takeover.target.role, locale)}: ${targetText(takeover.target, catalog)}`
      : copy.none;
  const separator = locale === 'zh' ? '、' : ', ';
  const limit = slot.unavailable_reason ? copy.unavailable(slot.unavailable_reason)
    : !snapshot.allow_repair_effort_step_up && !slot.restriction ? copy.stepUpOff : null;
  return {
    id: `${planKey}#${index}`,
    seat: planKey.startsWith('milestone:') ? `${copy.milestone} · ${role}` : role,
    start,
    next,
    highest: slot.highest_effort ? EFFORT_LABELS[slot.highest_effort] ?? slot.highest_effort : copy.none,
    fixed: slot.restriction ? copy.restrictions[slot.restriction] : null,
    fallbacks: slot.fallbacks.map((target) => targetText(target, catalog)).join(separator) || copy.none,
    limit,
  };
}

/** The domain of a per-domain plan (`task:<role>:<domain>`, `milestone:<domain>`); empty for the base plans. */
function planDomain(planKey: string): string {
  const [kind, role = '', domain = ''] = planKey.split(':');
  return kind === 'milestone' ? role : domain;
}

/**
 * One row per execution seat, in the server's order: task roles first, then the milestone repair seat. Each role
 * also has one plan per task domain; a domain row shows only where it differs from the role's other rows (for
 * example a scene target), and then names its domain.
 */
export function repairSlotRows(snapshot: RepairSnapshot, catalog: Catalog, locale: Locale): RepairSlotRow[] {
  const shown = new Set<string>();
  const domains = MESSAGES[locale].guided.m3.lineup.sceneMode.domains as Record<string, string>;
  return Object.entries(snapshot.plans).flatMap(([planKey, plan]) => plan.slots.flatMap((slot, index) => {
    const row = slotRow(planKey, slot, index, snapshot, catalog, locale);
    const signature = JSON.stringify({ ...row, id: '' });
    if (shown.has(signature)) return [];
    shown.add(signature);
    const domain = planDomain(planKey);
    return [domain ? { ...row, seat: `${row.seat} · ${domains[domain] ?? domain}` } : row];
  }));
}

/** What the launch confirmation shows for the repair path. */
export interface RepairPreviewView {
  allow: boolean;
  /** Absent while a saved launch is replayed: the saved choice is shown read-only. */
  onAllowChange?(allow: boolean): void;
  status: 'loading' | 'ready' | 'failed' | 'saved';
  rows: RepairSlotRow[];
  changed: boolean;
  onRetry?(): void;
}
