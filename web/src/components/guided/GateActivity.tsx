import { useEffect, useRef, useState } from 'react';
import type { GateLiveLog, GateReceipt } from '../../api/client';
import { formatDurationSec } from '../../engine/liveClock';
import type { Locale } from '../../i18n/messages';
import type { LiveRunSnapshot } from '../../types/graph';
import './GateActivity.css';

/** Gate scopes shown in a node's drawer. */
export type GateActivityScope = 'task' | 'milestone';
/** Gate scopes that may emit `gate_started` and live logs, including final sign-off gates. */
export type GateScope = GateActivityScope | 'final';

const POLL_MS = 3000;
const FOLLOW_PX = 40;

const copy = {
  en: {
    title: 'Gate checks', none: 'No gate check has run here yet.',
    running: (index: number, total: number) => `Running check ${index} of ${total}`,
    elapsed: 'Elapsed', limit: 'Time limit', waiting: 'Waiting for the first output…',
    finishedWaiting: 'This check has finished. Its result is being recorded.',
    logUnavailable: 'The live output is not available yet.',
    earlierOutput: 'Earlier output is cut; this is the latest part.',
    outputRegionAria: 'Live gate output',
    backToLatest: 'Jump to latest',
    passed: 'Passed', failed: 'Failed', exitCode: (code: number) => `exit code ${code}`,
    couldNotRun: (reason: string) => `Could not run: ${reason}`,
    took: 'took', output: 'End of the output',
  },
  zh: {
    title: '门禁检查', none: '暂无门禁检查记录',
    running: (index: number, total: number) => `正在执行第 ${index}/${total} 项检查`,
    elapsed: '已用', limit: '上限', waiting: '等待第一行输出…',
    finishedWaiting: '检查已完成，正在记录结果…',
    logUnavailable: '暂无法获取实时输出。',
    earlierOutput: '已省略较早输出',
    outputRegionAria: '门禁实时输出',
    backToLatest: '回到最新',
    passed: '通过', failed: '未通过', exitCode: (code: number) => `退出码 ${code}`,
    couldNotRun: (reason: string) => `无法运行：${reason}`,
    took: '用时', output: '输出末尾',
  },
} satisfies Record<Locale, Record<string, string | ((...args: number[]) => string) | ((reason: string) => string)>>;

/** A recorded `gate_started` event: one gate command that began running. */
export interface GateStart {
  event_id: number;
  index: number;
  total: number;
  command: string;
  timeout_sec: number | null;
  log_key: string;
  created_at: number;
}

/** One active gate command with its target scope and ID. */
export interface RunningGateItem extends GateStart {
  scope: GateScope;
  target_id: string;
}

function payloadOf(event: Record<string, unknown>): Record<string, unknown> {
  const raw = event.payload ?? event.payload_json;
  if (typeof raw === 'object' && raw !== null && !Array.isArray(raw)) return raw as Record<string, unknown>;
  if (typeof raw !== 'string') return {};
  try {
    const parsed: unknown = JSON.parse(raw);
    return typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed) ? parsed as Record<string, unknown> : {};
  } catch {
    return {};
  }
}

/** The newest gate command started for this target, when no receipt has been recorded after it. */
export function runningGate(
  events: readonly Record<string, unknown>[], receipts: readonly GateReceipt[] | null,
  scope: GateActivityScope, targetId: string,
): GateStart | null {
  let latest: GateStart | null = null;
  for (const event of events) {
    if (event.kind !== 'gate_started') continue;
    const p = payloadOf(event);
    if (p.scope !== scope || p.target_id !== targetId || typeof p.log_key !== 'string') continue;
    const id = Number(event.id);
    if (latest && id < latest.event_id) continue;
    latest = {
      event_id: id,
      index: Number(p.index) || 1,
      total: Number(p.total) || 1,
      command: typeof p.command === 'string' ? p.command : '',
      timeout_sec: typeof p.timeout_sec === 'number' ? p.timeout_sec : null,
      log_key: p.log_key,
      created_at: Number(event.created_at) || 0,
    };
  }
  if (!latest) return null;
  const start = latest;
  const recordedAfter = (receipts ?? []).some((r) => r.scope === scope && r.target_id === targetId && r.event_id > start.event_id);
  return recordedAfter ? null : latest;
}

/** All gate commands currently running across active tasks, milestones, and final sign-off, newest first. */
export function runningGates(
  snapshot: LiveRunSnapshot,
  receipts: readonly GateReceipt[] | null,
): RunningGateItem[] {
  const activeTargets = new Set<string>();
  for (const task of snapshot.tasks) {
    if (task.status === 'GATE_CHECKING') activeTargets.add(`task:${task.id}`);
  }
  for (const milestone of snapshot.milestones) {
    if (milestone.status === 'RUNNING') activeTargets.add(`milestone:${milestone.id}`);
  }
  let lastFinalStart = 0;
  let lastFinalEnd = 0;
  for (const event of snapshot.events) {
    const id = Number(event.id) || 0;
    if (event.kind === 'final_gate_started') lastFinalStart = Math.max(lastFinalStart, id);
    else if (
      event.kind === 'final_gate_approved'
      || event.kind === 'final_gate_failed'
      || event.kind === 'final_gate_rolled_back'
    ) {
      lastFinalEnd = Math.max(lastFinalEnd, id);
    }
  }
  if (snapshot.run?.id && (snapshot.run.status === 'READY_FOR_FINAL_GATE' || lastFinalStart > lastFinalEnd)) {
    activeTargets.add(`final:${snapshot.run.id}`);
  }
  if (activeTargets.size === 0) return [];

  const latestByTarget = new Map<string, RunningGateItem>();
  for (const event of snapshot.events) {
    if (event.kind !== 'gate_started') continue;
    const p = payloadOf(event);
    const scope = p.scope;
    const targetId = p.target_id;
    if ((scope !== 'task' && scope !== 'milestone' && scope !== 'final') || typeof targetId !== 'string') continue;
    if (typeof p.log_key !== 'string') continue;
    const key = `${scope}:${targetId}`;
    if (!activeTargets.has(key)) continue;
    const id = Number(event.id);
    const prev = latestByTarget.get(key);
    if (prev && id < prev.event_id) continue;
    latestByTarget.set(key, {
      scope,
      target_id: targetId,
      event_id: id,
      index: Number(p.index) || 1,
      total: Number(p.total) || 1,
      command: typeof p.command === 'string' ? p.command : '',
      timeout_sec: typeof p.timeout_sec === 'number' ? p.timeout_sec : null,
      log_key: p.log_key,
      created_at: Number(event.created_at) || 0,
    });
  }

  const running: RunningGateItem[] = [];
  for (const item of latestByTarget.values()) {
    if (item.scope === 'final' && lastFinalEnd > item.event_id) continue;
    const closed = (receipts ?? []).some(
      (r) => r.scope === item.scope && r.target_id === item.target_id && r.event_id > item.event_id,
    );
    if (!closed) running.push(item);
  }
  return running.sort((a, b) => b.event_id - a.event_id);
}

/** The closing `Ran N tests … OK / FAILED (…)` lines of a unittest run, if the output has them. */
export function testSummary(output: string): string | null {
  const ran = [...output.matchAll(/^Ran \d+ tests? in [\d.]+s\s*$/gm)].pop();
  if (!ran || ran.index === undefined) return null;
  const rest = output.slice(ran.index + ran[0].length);
  const verdict = /^(OK(?: \([^)]*\))?|FAILED \([^)]*\))\s*$/m.exec(rest);
  return verdict ? `${ran[0].trim()} · ${verdict[1]}` : ran[0].trim();
}

/** Never present an intermediate platform summary that contradicts the command's own result. */
function consistentSummary(output: string, passed: boolean | null): string | null {
  const summary = testSummary(output);
  if (!summary || passed === null) return summary;
  const verdict = summary.includes(' · FAILED') ? false : summary.includes(' · OK') ? true : null;
  return verdict === null || verdict === passed ? summary : null;
}

/**
 * Read a live log now and every `intervalMs` until it reports finished or `stop` is called.
 * `onLog(null)` reports a failed read.
 */
export function pollGateLog(
  load: () => Promise<GateLiveLog>, onLog: (log: GateLiveLog | null) => void, intervalMs = POLL_MS,
): () => void {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const read = () => {
    load().then((log) => {
      if (stopped) return;
      onLog(log);
      if (!log.finished) timer = setTimeout(read, intervalMs);
    }, () => {
      if (stopped) return;
      onLog(null);
      timer = setTimeout(read, intervalMs);
    });
  };
  read();
  return () => { stopped = true; clearTimeout(timer); };
}

export function LiveGate({ runId, gate, locale, nowSec, loadLog, fillHeight = false }: {
  runId: string; gate: GateStart; locale: Locale; nowSec: number;
  loadLog?: (runId: string, logKey: string) => Promise<GateLiveLog>;
  fillHeight?: boolean;
}) {
  const [state, setState] = useState<{ key: string; log: GateLiveLog | null; failed: boolean } | null>(null);
  const key = `${runId}:${gate.log_key}`;
  // The caller may pass a new function on every render; polling restarts only for another log.
  const loadRef = useRef(loadLog);
  loadRef.current = loadLog;
  const canLoad = Boolean(loadLog);
  useEffect(() => {
    if (!canLoad) return undefined;
    return pollGateLog(
      () => loadRef.current ? loadRef.current(runId, gate.log_key) : Promise.reject(new Error('no loader')),
      (log) => setState((prev) => (
        log ? { key, log, failed: false } : { key, log: prev?.key === key ? prev.log : null, failed: true }
      )),
    );
  }, [key, runId, gate.log_key, canLoad]);
  const current = state?.key === key ? state : null;
  return (
    <LiveGateView gate={gate} locale={locale} nowSec={nowSec}
      log={current?.log ?? null} failed={current?.failed ?? false} fillHeight={fillHeight} />
  );
}

/** The running gate command with the latest tail of its output. */
export function LiveGateView({ gate, locale, nowSec, log, failed, fillHeight = false }: {
  gate: GateStart; locale: Locale; nowSec: number; log: GateLiveLog | null; failed: boolean;
  fillHeight?: boolean;
}) {
  const t = copy[locale];
  const finished = log?.finished ?? false;
  const elapsed = Math.max(0, nowSec - gate.created_at);
  const summary = log ? consistentSummary(log.text, log.finished && log.exit_code !== null ? log.exit_code === 0 : null) : null;
  // Keep the newest output in view unless the user scrolled up to read.
  const outputRef = useRef<HTMLPreElement>(null);
  const [following, setFollowing] = useState(true);
  const text = log?.text;
  useEffect(() => {
    setFollowing(true);
  }, [gate.log_key]);
  useEffect(() => {
    const el = outputRef.current;
    if (!el) setFollowing(true);
    else if (following) el.scrollTop = el.scrollHeight;
  }, [text, following, gate.log_key]);
  return (
    <div className="gate-activity__live" data-field="gate-live" data-fill={fillHeight ? 'true' : undefined}>
      <p className="gate-activity__live-head">
        <span className="gate-activity__pulse" aria-hidden="true" />
        <strong>{t.running(gate.index, gate.total)}</strong>
      </p>
      <code className="gate-activity__command">{gate.command}</code>
      <p className="gate-activity__meta">
        {t.elapsed} {formatDurationSec(elapsed, locale, true)}
        {gate.timeout_sec ? <> · {t.limit} {formatDurationSec(gate.timeout_sec, locale)}</> : null}
      </p>
      {finished ? <p>{t.finishedWaiting}</p> : null}
      {summary ? <p className="gate-activity__summary">{summary}</p> : null}
      {failed && !log ? <p className="gate-activity__meta">{t.logUnavailable}</p> : null}
      {log && log.truncated ? <p className="gate-activity__meta">{t.earlierOutput}</p> : null}
      {log && log.text ? (
        <pre ref={outputRef} className="gate-activity__output" data-field="gate-live-output"
          tabIndex={0} role="region" aria-label={t.outputRegionAria}
          onScroll={(event) => {
            const el = event.currentTarget;
            setFollowing(el.scrollHeight - el.scrollTop - el.clientHeight <= FOLLOW_PX);
          }}>{log.text}</pre>
      ) : !failed ? <p className="gate-activity__meta">{t.waiting}</p> : null}
      {log && log.text && !following ? (
        <button type="button" className="gate-activity__latest" onClick={() => setFollowing(true)}>
          {t.backToLatest}
        </button>
      ) : null}
    </div>
  );
}

function ReceiptRow({ receipt, locale }: { receipt: GateReceipt; locale: Locale }) {
  const t = copy[locale];
  const passed = receipt.exit_code === 0;
  const summary = consistentSummary(receipt.output_tail, receipt.environment_error ? false : passed);
  return (
    <li className="gate-activity__receipt" data-field="gate-receipt" data-passed={passed}
      data-gate-environment-error={receipt.environment_error ? 'true' : undefined}>
      <code className="gate-activity__command">{receipt.command}</code>
      <p className="gate-activity__meta">
        <strong className={passed ? 'gate-activity__pass' : 'gate-activity__fail'}>{passed ? t.passed : t.failed}</strong>
        {' · '}{receipt.environment_error ? t.couldNotRun(receipt.environment_error) : t.exitCode(receipt.exit_code)}
        {' · '}{t.took} {formatDurationSec(receipt.duration_sec, locale)}
      </p>
      {summary ? <p className="gate-activity__summary">{summary}</p> : null}
      {receipt.output_tail ? (
        <details>
          <summary>{t.output}</summary>
          <pre className="gate-activity__output">{receipt.output_tail}</pre>
        </details>
      ) : null}
    </li>
  );
}

/** Gate commands of one task or milestone: the one running now, then the recorded receipts, newest first. */
export function GateActivity({ runId, scope, targetId, events, receipts, active, locale, nowSec, loadLog }: {
  runId: string;
  scope: GateActivityScope;
  targetId: string;
  events: readonly Record<string, unknown>[];
  receipts: readonly GateReceipt[] | null;
  /** Whether the task or milestone is still running; a stale `gate_started` is never shown as live. */
  active: boolean;
  locale: Locale;
  nowSec?: number;
  loadLog?: (runId: string, logKey: string) => Promise<GateLiveLog>;
}) {
  const t = copy[locale];
  const live = active ? runningGate(events, receipts, scope, targetId) : null;
  const own = (receipts ?? []).filter((r) => r.scope === scope && r.target_id === targetId)
    .sort((a, b) => b.event_id - a.event_id);
  return (
    <section className="context-drawer__section gate-activity" data-field="gate-activity">
      <h3>{t.title}</h3>
      {live ? (
        <LiveGate runId={runId} gate={live} locale={locale} nowSec={nowSec ?? Date.now() / 1000} loadLog={loadLog} />
      ) : null}
      {own.length > 0 ? (
        <ul className="gate-activity__receipts">
          {own.map((receipt) => <ReceiptRow key={receipt.event_id} receipt={receipt} locale={locale} />)}
        </ul>
      ) : null}
      {!live && own.length === 0 ? <p className="context-drawer__hint">{t.none}</p> : null}
    </section>
  );
}
