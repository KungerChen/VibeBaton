import { useLayoutEffect, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ApiError, type BatonApiClient } from '../../api/client';
import type { RecoveryPlan } from '../../api/recovery';
import { formatRoute } from '../../lib/hashRoute';
import { Modal } from '../ui/Modal';
import { Button } from '../ui/button';
import { FailedRunDecisionPanel, shortRunId, type FailedRunDecisionPanelProps } from './ContextDrawer';
import { recoveryCopy, recoveryInstruction, recoveryRoute } from './recoveryCopy';
import './RecoveryDialog.css';

type Props = FailedRunDecisionPanelProps & {
  client: BatonApiClient | null;
  workspacePath?: string;
  readingRun?: boolean;
  children?: ReactNode;
};

export default function RecoveryDialog({ client, workspacePath, children, readingRun, ...panel }: Props) {
  const { locale, runId, diagnosis, onLater } = panel;
  const copy = recoveryCopy[locale];
  const [plan, setPlan] = useState<RecoveryPlan>();
  const [notice, setNotice] = useState<'workspace' | 'changed' | 'legacy' | 'unavailable'>();
  const [attempt, setAttempt] = useState(0);
  const [sending, setSending] = useState<'plan' | 'manual'>();
  // Load on first expansion. A folded panel still owns its retry and handoff drafts.
  const [advanced, setAdvanced] = useState<boolean>();
  const pending = useRef(false);
  const sequence = useRef(0);
  const later = useRef<HTMLButtonElement>(null);
  const refresh = () => setAttempt(n => n + 1);
  const remote = client?.remoteAuthInfo?.is_remote;
  // A newer stream snapshot may temporarily displace this run. Keep its draft and last valid event.
  const [refreshKey, setRefreshKey] = useState(diagnosis?.refreshKey);
  useEffect(() => {
    if (!readingRun && !sending) setRefreshKey(diagnosis?.refreshKey);
  }, [readingRun, sending, diagnosis?.refreshKey]);
  const checks = useMemo(() => [refreshKey, attempt], [refreshKey, attempt]);
  const unavailable = notice === 'unavailable';
  const actionBusy = !!readingRun || panel.busy || panel.disabled || !!sending;
  const busy = actionBusy || unavailable;
  const executable = !children && !!client && !busy && !remote && plan?.state === 'ready'
    && plan.can_execute === true && plan.action !== 'manual' && !!plan.plan_id.trim();

  // 不能自动修时，主按钮没有用处：收起它，直接展开可选的处理办法。
  const manual = plan?.state === 'blocked' && !children && !panel.disabled;
  useEffect(() => { if (manual) setAdvanced(true); }, [manual]);

  useLayoutEffect(() => {
    const origin = document.activeElement as HTMLElement | null;
    return () => {
      sequence.current++;
      queueMicrotask(() => { if (origin?.isConnected) origin.focus(); });
    };
  }, []);

  useEffect(() => { later.current?.focus(); }, []);

  function beginRunChange(source: 'plan' | 'manual' = 'manual') {
    if (pending.current) return null;
    pending.current = true;
    setSending(source);
    return () => {
      pending.current = false;
      setSending(undefined);
    };
  }

  async function request(id?: string) {
    if (!client || pending.current) return;
    const token = ++sequence.current;
    const finish = id ? beginRunChange('plan') : undefined;
    try {
      const next = await (id ? client.executeRecovery(runId, id, locale) : client.getRecovery(runId));
      if (token !== sequence.current) return;
      if (next.run_id !== runId || typeof next.plan_id !== 'string'
        || ![next.paths, next.evidence].every(lines => Array.isArray(lines) && lines.every(line => typeof line === 'string'))
        || ![next.problem, next.preserved, next.next_step, next.authorization, next.cost ?? ''].every(text => typeof text === 'string')) {
        throw new Error('Invalid recovery plan');
      }
      setPlan(next);
      setNotice(previous => !id && previous === 'changed' ? previous : undefined);
      if (id && next.state === 'blocked') refresh();
      if (id || (plan && plan.state !== next.state)) diagnosis?.onRetried();
    } catch (error) {
      if (token !== sequence.current) return;
      setPlan(undefined);
      if (error instanceof ApiError && error.code === 'WORKSPACE_CHANGED') setNotice('workspace');
      else if (id && error instanceof ApiError && error.status === 409) {
        setNotice('changed');
        refresh();
      } else setNotice(!id && error instanceof ApiError && error.status === 404 ? 'legacy' : 'unavailable');
    } finally {
      finish?.();
    }
  }

  useEffect(() => {
    if (!client) {
      sequence.current++;
      setPlan(undefined);
      setNotice(undefined);
      return;
    }
    void request();
  }, [client, runId, attempt, refreshKey]);
  useEffect(() => {
    if (!plan || sending || !['accepted', 'waiting'].includes(plan.state)) return;
    const timer = setTimeout(refresh, 2000);
    return () => clearTimeout(timer);
  }, [plan, sending]);

  return (
    <Modal open title={copy.title + ' · ' + shortRunId(runId)} onClose={onLater}>
      <section className="recovery-dialog" data-run={runId}>
        <p role="status">{!client ? copy.workspace : sending === 'plan' ? copy.sending : plan ? copy[plan.state] : notice ? copy[notice] : copy.loading}</p>
        {plan && notice === 'changed' && <p role="alert">{copy.changed}</p>}
        {plan && <dl>{(['problem', 'preserved', 'next_step', 'authorization'] as const).map(field =>
          <div key={field}>
            <dt>{copy[field]}</dt>
            <dd>{(field === 'problem' && plan.action !== 'milestone' ? plan.problem : recoveryInstruction(plan[field], locale)) || copy.unknown}</dd>
          </div>)}</dl>}
        <div className="context-drawer__actions">
          {remote ? <a href={formatRoute(recoveryRoute(runId, workspacePath))}>{copy.desktop}</a>
            : !manual && <Button variant="default" disabled={!executable} onClick={() => { if (executable && plan) void request(plan.plan_id); }}>{copy.title}</Button>}
          <button ref={later} className="context-drawer__button" onClick={onLater}>{copy.later}</button>
          {client && notice && !plan && <button className="context-drawer__button" disabled={actionBusy} onClick={refresh}>{copy.refresh}</button>}
        </div>
        {plan && <details>
          <summary>{copy.details}</summary>
          <p>{copy.cost} · {plan.cost ? recoveryInstruction(plan.cost, locale) : copy.unknown}</p>
          {[...plan.paths, ...plan.evidence].map((line, index) => <pre key={index}>{line}</pre>)}
        </details>}
        {!remote && client && notice !== 'workspace' && children}
        {!remote && client && !children && (!panel.disabled || (readingRun && advanced !== undefined))
          && (notice === 'legacy' || plan?.state === 'ready' || plan?.state === 'blocked' || (unavailable && advanced !== undefined)) &&
          <details open={advanced} onToggle={event => setAdvanced(event.currentTarget.open)}>
            <summary>{manual ? copy.choose : copy.advanced}</summary>
            {advanced !== undefined && <FailedRunDecisionPanel {...panel} primary={manual} disabled={busy} advanced
              diagnosis={diagnosis && { ...diagnosis, refreshKey: checks, beginRunChange }} />}
          </details>}
      </section>
    </Modal>
  );
}
