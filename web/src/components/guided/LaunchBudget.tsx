import { useEffect, useMemo, useState } from 'react';
import type {
  ApiError, BatonApiClient, PhaseMetric, UnattendedOverrides, UnattendedPreview, UnattendedPreviewRequest,
} from '../../api/client';
import { useI18n } from '../../i18n';
import { sameWorkspace, type WorkspaceIdentity } from '../../lib/workspaceEvents';

export interface LaunchBudgetSource {
  client: Partial<Pick<BatonApiClient, 'previewUnattended' | 'withRunWorkspace'>>;
  workspace: WorkspaceIdentity;
  parentRunId?: string;
  conflict?: ApiError;
}

export function useLaunchBudget(source: LaunchBudgetSource | undefined,
  choices: Pick<UnattendedPreviewRequest, 'size' | 'approval_policy' | 'pause_after_plan'>,
  inherited: boolean, disabled: boolean) {
  const { messages: { unattended: copy, guided, settings, approvalPolicy } } = useI18n();
  const client = source?.client;
  const conflict = source?.conflict?.unattendedChange === 'UNATTENDED_PREVIEW_CHANGED' ? source.conflict : undefined;
  const identity = source && client?.previewUnattended && (!inherited || source.parentRunId)
    ? { expected_workspace: source.workspace, parent_run_id: source.parentRunId } : null;
  // A new confirmation, workspace generation or server rejection invalidates edits and tokens together.
  const scope = useMemo(() => identity, [client, JSON.stringify(identity), conflict]);
  const body = useMemo(() => scope && { ...scope, ...choices }, [scope, JSON.stringify(choices)]);
  const [edit, setEdit] = useState<{ scope: typeof scope; values: UnattendedOverrides }>();
  const draft = edit?.scope === scope ? edit.values : undefined;
  const [reply, setReply] = useState<{ scope: typeof scope; body: typeof body; draft?: UnattendedOverrides; data?: UnattendedPreview }>();
  const invalid = Object.values(draft?.limits ?? {}).some(({ warn, stop }) =>
    !Number.isSafeInteger(warn) || warn < 1 || (stop !== null && (!Number.isSafeInteger(stop) || stop <= warn)));
  useEffect(() => {
    if (!body || invalid) return;
    const api = client?.withRunWorkspace?.(body.expected_workspace) ?? client;
    const controller = new AbortController();
    const receive = (data?: UnattendedPreview) => {
      if (controller.signal.aborted) return;
      const valid = data && sameWorkspace(data.workspace, body.expected_workspace) && (!data.settings.enabled || data.confirmation);
      setReply({ scope, body, draft, data: valid ? data : undefined });
    };
    if (api?.previewUnattended) api.previewUnattended({ ...body, unattended: draft }, controller.signal).then(receive, () => receive());
    else receive();
    return () => controller.abort();
  }, [client, scope, body, draft, invalid]);

  const current = scope && reply?.scope === scope ? reply : undefined;
  const data = current?.data;
  const ready = current?.body === body && current?.draft === draft;
  const blocked = !!scope && (!data || !ready);
  const update = (values: UnattendedOverrides) => setEdit({ scope, values: { ...draft, ...values } });
  const status = invalid ? <p role="alert">{copy.stop} &gt; {copy.warn} &gt; 0</p> : blocked && (ready
    ? <button type="button" onClick={() => update({})}>{copy.limits} · {guided.relay.retry}</button>
    : <p role="status">{copy.limits} · {settings.working}</p>);
  const warning = conflict && <p role="alert">{copy.UNATTENDED_PREVIEW_CHANGED}</p>;
  if (!data?.settings.enabled) return { blocked, card: <>{warning}{status}{data && <p>{copy.title} · {settings.off}</p>}</> };

  const { confirm_node_budget, use_recommended_limits } = data.settings;
  const custom = !confirm_node_budget || data.pause_after_plan || data.approval_policy.preset !== 'smart_guard'
    || draft?.limits || use_recommended_limits || draft?.use_recommended_limits;
  const readOnly = inherited || (use_recommended_limits && draft?.use_recommended_limits === undefined);
  const coverage = ({ reported, total }: UnattendedPreview['coverage']) => total
    ? `${reported}/${total} (${Math.round(100 * reported / total)}%)${reported < total ? ` · ${total - reported} × ${settings.unknown} USD` : ''}`
    : settings.unknown;
  const labels = { ...copy, invocations: guided.limits.fields.max_invocations, model_minutes: guided.limits.fields.max_model_minutes };
  const card = <section className="guided-launch-bar__bindings" aria-label={copy.limits}>
    {warning}
    <h4>{copy.title} · {settings.on}{custom && ` · ${approvalPolicy.presets.custom}`}</h4>
    <p>{copy.confirmNodeBudget} · {confirm_node_budget ? settings.on : settings.off}</p>
    <p>{guided.m3.launch.pauseAfterPlan} · {data.pause_after_plan ? settings.on : settings.off}</p>
    <table><thead><tr><th>{copy.limits}</th><th>{copy.warn}</th><th>{copy.stop}</th><th>{copy.remaining}</th></tr></thead>
      <tbody>{(Object.keys(data.limits) as PhaseMetric[]).map(metric => {
        const limit = draft?.limits?.[metric] ?? data.limits[metric];
        const field = (key: 'warn' | 'stop') => {
          const value = limit[key];
          if (value === null) return copy.warnOnly;
          if (readOnly) return value;
          return <input type="number" required min={key === 'warn' ? 1 : (limit.warn || 0) + 1} style={{ width: '100%' }}
            aria-label={`${labels[metric]} · ${copy[key]}`} value={Number.isNaN(value) ? '' : value} disabled={disabled}
            onChange={e => update({ limits: { ...draft?.limits, [metric]: { ...limit, [key]: e.currentTarget.valueAsNumber } } })} />;
        };
        return <tr key={metric}><th scope="row">{labels[metric]}</th><td>{field('warn')}</td><td>{field('stop')}</td>
          <td>{blocked ? '—' : data.remaining[metric] ?? '—'}</td></tr>;
      })}</tbody>
    </table>
    <p>{copy.historyCoverage} · {coverage(data.history_coverage)}</p>
    <p>{copy.coverage} · {coverage(data.coverage)}</p>
    <p>{copy.costHint}</p>
    {!readOnly && <label><input type="checkbox" disabled={disabled} checked={draft?.use_recommended_limits ?? false}
      onChange={e => update({ use_recommended_limits: e.currentTarget.checked })} />{copy.useRecommended}</label>}
    {status}
  </section>;
  return { blocked, card, policy: data.approval_policy, fields: { ...draft, confirmation: data.confirmation } };
}
