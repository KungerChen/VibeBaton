import './OpenCodeApiSettings.css';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useI18n } from '../../i18n';
import { Button } from '../ui/button';
import { Input } from '../ui/input';
import { Segmented } from '../ui/Segmented';
import { Switch } from '../ui/switch';
import {
  CredentialRows, OPENCODE_CREDENTIAL_KEY, useCredentialStatuses, type CredentialStatusSource,
} from './CredentialSettings';
import { formatContextWindowRange, resolveProviderContextWindow } from './ProviderTools';

export interface OpenCodeMe {
  workspace?: { id?: string; name?: string } | null;
  credential?: { type?: string; name?: string; prefix?: string } | null;
  effective_role?: string;
  scopes?: string[];
}

export interface OpenCodeStatusResponse {
  configured: boolean;
  api_key_masked: string;
  use_go: boolean;
  me: OpenCodeMe | null;
  me_error: string;
  models_count: number;
  models_cached_at: number | null;
}

export interface OpenCodeModelItem {
  id: string;
  name: string;
  canonical_id?: string;
  provider_bucket: string;
  recommended_api: string;
  base_url: string;
  efforts: string[];
  context_window?: number | null;
  provider_context_windows?: Record<string, number>;
  max_output?: number | null;
  cost_input?: number | null;
  cost_output?: number | null;
  cost_cache_read?: number | null;
  go_monthly_usage?: Record<string, number>;
  go_zdr?: boolean | null;
  go_training?: boolean | null;
}

export interface OpenCodeModelsResponse {
  use_go: boolean;
  provider_bucket: string;
  source: string;
  cached_at: number;
  models: OpenCodeModelItem[];
}

export interface OpenCodeUsageModelRow {
  provider: string;
  model: string;
  requests: number;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cost_usd: number;
}

export interface OpenCodeUsageResponse {
  configured: boolean;
  range: '7d' | '30d' | '90d';
  usage: {
    range: string;
    totals: {
      requests: number;
      input_tokens: number;
      output_tokens: number;
      cache_read_tokens: number;
      cache_write_tokens: number;
      cost_usd: number;
    };
    by_provider: { provider: string; requests: number; cost_usd: number }[];
    by_model: OpenCodeUsageModelRow[];
    by_day: { day: string; requests: number; cost_usd: number }[];
  } | null;
  usage_error: string;
  budget_policies: Record<string, unknown>[];
  budget_error: string;
}

export interface OpenCodeApiClient {
  getStatus(): Promise<OpenCodeStatusResponse>;
  updateSettings(patch: { use_go: boolean }): Promise<OpenCodeStatusResponse>;
  getModels(options?: { useGo?: boolean; refresh?: boolean }): Promise<OpenCodeModelsResponse>;
  getUsage(range?: '7d' | '30d' | '90d'): Promise<OpenCodeUsageResponse>;
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  if (typeof globalThis.fetch !== 'function') {
    throw new Error('Fetch unavailable');
  }
  const response = await globalThis.fetch(url, init);
  const body = (await response.json().catch(() => null)) as Record<string, unknown> | null;
  if (!response.ok) {
    const message = typeof body?.error === 'string' ? body.error : `HTTP ${response.status}`;
    throw new Error(message);
  }
  return body as T;
}

export const defaultOpenCodeApiClient: OpenCodeApiClient = {
  getStatus: () => fetchJson('/api/opencode/status'),
  updateSettings: (patch) =>
    fetchJson('/api/opencode/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch),
    }),
  getModels: ({ useGo, refresh } = {}) => {
    const params = new URLSearchParams();
    if (useGo !== undefined) params.set('use_go', useGo ? 'true' : 'false');
    if (refresh) params.set('refresh', '1');
    const qs = params.toString();
    return fetchJson(`/api/opencode/models${qs ? `?${qs}` : ''}`);
  },
  getUsage: (range = '30d') => fetchJson(`/api/opencode/usage?range=${range}`),
};

export interface OpenCodeApiSettingsProps {
  client?: OpenCodeApiClient;
  credentials?: CredentialStatusSource | Pick<CredentialStatusSource, 'client'>;
  onToast?(message: string, kind?: 'ok' | 'err'): void;
  onModelsChanged?(): void;
}

const COPY = {
  en: {
    title: 'OpenCode API',
    note: 'Direct Console & Inference integration: Go / pay-as-you-go switch, live models, and quota.',
    apiKey: 'OpenCode API key',
    configured: 'Configured',
    notConfigured: 'Not configured',
    goLabel: 'Go',
    paygLabel: 'Pay-as-you-go',
    modelsShort: '{count} models',
    workspace: 'Workspace & Key scopes',
    role: 'Role',
    scopeCount: '{count} scopes',
    useGo: 'Use OpenCode Go subscription',
    useGoHint: 'On: OpenCode Go (/inference/go) monthly allowance. Off: pay-as-you-go (/inference).',
    goSwitchedOn: 'Switched to OpenCode Go',
    goSwitchedOff: 'Switched to OpenCode pay-as-you-go Models',
    modelsTitle: 'Available models',
    refreshModels: 'Refresh models',
    searchPlaceholder: 'Filter by name, ID, or protocol...',
    noModels: 'No chat models loaded yet.',
    modelCol: 'Model',
    protocolCol: 'API',
    effortsCol: 'Efforts',
    contextCol: 'Context',
    quotaCol: 'Go Monthly Limit / Price',
    usageTitle: 'Quota & Usage',
    refreshUsage: 'Refresh usage',
    requests: 'Requests',
    tokens: 'Tokens',
    cost: 'Cost',
    byModel: 'Usage by model',
    noUsage: 'No usage records in this period.',
    budgets: 'Budget policies',
    noBudgets: 'No budget policies configured.',
    noteLimitation: 'OpenCode public API reports Go per-model monthly allowances, usage export, and budget policies; remaining wallet balance and 5-hour rolling window are shown in the OpenCode web Console.',
  },
  zh: {
    title: 'OpenCode API',
    note: '直连 OpenCode Console 与推理接口：支持 Go / 按量切换、模型清单与额度统计。',
    apiKey: 'OpenCode API 密钥',
    configured: '已配置',
    notConfigured: '未配置',
    goLabel: 'Go 订阅',
    paygLabel: '按量计费',
    modelsShort: '{count} 个模型',
    workspace: '工作区与密钥权限',
    role: '角色',
    scopeCount: '{count} 项权限',
    useGo: '使用 OpenCode Go 订阅',
    useGoHint: '开启：走 OpenCode Go（/inference/go）按月度额度调用；关闭：走按量计费（/inference）。',
    goSwitchedOn: '已切换为 OpenCode Go 模式',
    goSwitchedOff: '已切换为 OpenCode 非 Go（按量计费）模式',
    modelsTitle: '可用模型清单',
    refreshModels: '刷新清单',
    searchPlaceholder: '按名称、模型 ID 或协议筛选…',
    noModels: '暂未加载模型清单。',
    modelCol: '模型',
    protocolCol: '协议',
    effortsCol: '思考强度',
    contextCol: '上下文',
    quotaCol: 'Go 月度额度 / 价格',
    usageTitle: '额度与用量统计',
    refreshUsage: '刷新用量',
    requests: '请求数',
    tokens: 'Token 总量',
    cost: '费用',
    byModel: '按模型用量明细',
    noUsage: '该时间段内暂无用量记录。',
    budgets: '预算策略（Budget Policies）',
    noBudgets: '当前未配置预算策略。',
    noteLimitation: '说明：OpenCode 公开 API 提供各模型 Go 月度额度、用量导出与预算策略；账户余额与 5 小时滚动窗口实时剩余请以 OpenCode 网页控制台为准。',
  },
} as const;

function formatContext(tokens: number | null | undefined): string {
  if (!tokens) return '—';
  if (tokens >= 1_000_000) return `${(tokens / 1_000_000).toFixed(tokens % 1_000_000 === 0 ? 0 : 1)}M`;
  if (tokens >= 1000) return `${Math.round(tokens / 1000)}K`;
  return String(tokens);
}

function formatGoQuota(model: OpenCodeModelItem): string {
  const go = model.go_monthly_usage;
  if (go && Object.keys(go).length > 0) {
    const order = ['go', 'go-plus', 'go-teams'];
    const keys = [...order.filter((k) => k in go), ...Object.keys(go).filter((k) => !order.includes(k))];
    return keys.map((k) => `${k}: $${go[k]}`).join(' · ');
  }
  if (model.cost_input != null || model.cost_output != null) {
    return `$${model.cost_input ?? 0} / $${model.cost_output ?? 0} per 1M`;
  }
  return '—';
}

function formatUsd(amount: number): string {
  if (!Number.isFinite(amount)) return '$0';
  return `$${Number(amount.toFixed(4))}`;
}

function formatBudgetSummary(policy: Record<string, unknown>): string {
  const name = typeof policy.name === 'string' && policy.name ? policy.name : String(policy.id ?? 'Policy');
  const rules = Array.isArray(policy.rules) ? policy.rules : [];
  const parts: string[] = [];
  for (const rule of rules) {
    if (!rule || typeof rule !== 'object') continue;
    const r = rule as Record<string, unknown>;
    const period = typeof r.period === 'string' ? r.period : typeof r.kind === 'string' ? r.kind : '';
    const cents = typeof r.limitCents === 'number'
      ? r.limitCents
      : typeof r.limit_cents === 'number'
        ? r.limit_cents
        : null;
    if (cents !== null) {
      parts.push(`${period ? `${period} ` : ''}$${(cents / 100).toFixed(2)}`);
    }
  }
  if (parts.length > 0) return `${name}: ${parts.join(', ')}`;
  return name;
}

/**
 * Collapsible OpenCode API panel embedded inside CredentialSettings, with collapsible
 * secondary sub-menus for key entry, workspace scopes, live model catalog, and usage/budgets.
 */
export function OpenCodeApiSettings({ client = defaultOpenCodeApiClient, credentials, onToast, onModelsChanged }: OpenCodeApiSettingsProps) {
  const { locale, messages } = useI18n();
  const copy = COPY[locale];
  const sharedCredentials = credentials && 'statuses' in credentials ? credentials : null;
  const credentialClient = credentials?.client;
  const [ownStatuses, setOwnStatuses] = useCredentialStatuses(sharedCredentials ? undefined : credentialClient);
  const credentialStatuses = sharedCredentials?.statuses ?? ownStatuses;
  const onCredentialStatuses = sharedCredentials?.onStatuses ?? setOwnStatuses;
  const [status, setStatus] = useState<OpenCodeStatusResponse | null>(null);
  const [modelsData, setModelsData] = useState<OpenCodeModelsResponse | null>(null);
  const [usageData, setUsageData] = useState<OpenCodeUsageResponse | null>(null);
  const [range, setRange] = useState<'7d' | '30d' | '90d'>('30d');
  const [filter, setFilter] = useState('');
  const [savingKey, setSavingKey] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const statusRead = useRef(0);
  const modelRead = useRef(0);
  const usageRead = useRef(0);

  const loadModels = useCallback(async (useGo?: boolean, refresh = false) => {
    const read = ++modelRead.current;
    try {
      const result = await client.getModels({ useGo, refresh });
      if (read === modelRead.current) {
        setModelsData(result);
        setError('');
      }
    } catch (cause) {
      if (read === modelRead.current && (typeof globalThis.fetch === 'function' || client !== defaultOpenCodeApiClient)) {
        setError(cause instanceof Error ? cause.message : String(cause));
      }
    }
  }, [client]);

  const loadUsage = useCallback(async (nextRange: '7d' | '30d' | '90d') => {
    const read = ++usageRead.current;
    try {
      const result = await client.getUsage(nextRange);
      if (read === usageRead.current) setUsageData(result);
    } catch (cause) {
      if (read === usageRead.current && (typeof globalThis.fetch === 'function' || client !== defaultOpenCodeApiClient)) {
        setError(cause instanceof Error ? cause.message : String(cause));
      }
    }
  }, [client]);

  useEffect(() => {
    let active = true;
    const read = ++statusRead.current;
    void client.getStatus().then((st) => {
      if (!active || read !== statusRead.current) return;
      setStatus(st);
      void loadModels(st.use_go, false);
      if (st.configured) void loadUsage(range);
    }).catch((cause) => {
      if (active && read === statusRead.current && (typeof globalThis.fetch === 'function' || client !== defaultOpenCodeApiClient)) {
        setError(cause instanceof Error ? cause.message : String(cause));
      }
    });
    return () => { active = false; };
  }, [client, loadModels, loadUsage, range]);

  async function handleToggleGo(nextGo: boolean) {
    if (busy || savingKey) return;
    ++statusRead.current;
    setBusy(true);
    setError('');
    try {
      const updated = await client.updateSettings({ use_go: nextGo });
      setStatus(updated);
      await loadModels(updated.use_go, false);
      onModelsChanged?.();
      onToast?.(nextGo ? copy.goSwitchedOn : copy.goSwitchedOff, 'ok');
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : String(cause);
      setError(message);
      onToast?.(message, 'err');
    } finally {
      setBusy(false);
    }
  }

  async function refreshAfterCredentialWrite() {
    // Responses for the previous credential must not refill the account's usage or model list.
    const read = ++statusRead.current;
    ++modelRead.current;
    ++usageRead.current;
    setBusy(true);
    setStatus((previous) => previous && {
      ...previous, me: null, me_error: '', models_count: 0, models_cached_at: null,
    });
    setModelsData(null);
    setUsageData(null);
    setError('');
    try {
      const updated = await client.getStatus();
      if (read === statusRead.current) {
        setStatus(updated);
        await loadModels(updated.use_go, true);
        if (updated.configured) await loadUsage(range);
      }
    } catch (cause) {
      if (read === statusRead.current) setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
      onModelsChanged?.();
    }
  }

  const filteredModels = useMemo(() => {
    const rows = modelsData?.models ?? [];
    const q = filter.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((m) =>
      m.id.toLowerCase().includes(q)
      || m.name.toLowerCase().includes(q)
      || m.recommended_api.toLowerCase().includes(q),
    );
  }, [filter, modelsData]);

  const useGo = status?.use_go ?? true;
  const credentialStatus = credentialStatuses?.find(({ provider_key }) => provider_key === OPENCODE_CREDENTIAL_KEY);
  const configured = credentialStatus?.configured ?? status?.configured ?? false;
  const masked = credentialStatus?.masked ?? status?.api_key_masked ?? '';
  const me = status?.me;
  const scopes = Array.isArray(me?.scopes) ? me.scopes : [];
  const totals = usageData?.usage?.totals;
  const modelCount = modelsData?.models.length ?? status?.models_count ?? 0;
  const channelWindowRange = useMemo(() => {
    const windows = (modelsData?.models ?? [])
      .map((model) => resolveProviderContextWindow({
        context_window: model.context_window ?? undefined,
        provider_context_windows: model.provider_context_windows,
      }, 'opencode_http'))
      .filter((value): value is number => value !== null);
    return windows.length > 0
      ? formatContextWindowRange(Math.min(...windows), Math.max(...windows))
      : null;
  }, [modelsData]);
  const healthState = configured && status
    ? status.me_error
      ? 'doctorFailed'
      : status.me
        ? 'doctorOk'
        : null
    : null;

  return (
    <details
      className="settings-item settings-details opencode-settings"
      data-opencode-settings="true"
    >
      <summary>
        <span className="settings-item__text">
          <span className="settings-item__label">{copy.title}</span>
          <span className="settings-item__description">{copy.note}</span>
        </span>
        <span className="settings-details__value opencode-settings__pills">
          <span className="settings-pill" data-state={configured ? 'set' : 'unset'}>
            {configured ? copy.configured : copy.notConfigured}
          </span>
          {healthState && (
            <span className="settings-pill" data-state={healthState}>
              {messages.settings[healthState]}
            </span>
          )}
          <span className="settings-pill" data-state="unknown">
            {useGo ? copy.goLabel : copy.paygLabel}
          </span>
          <span className="settings-pill" data-state={modelCount > 0 ? 'set' : 'unset'} data-opencode-window-summary="true">
            {copy.modelsShort.replace('{count}', String(modelCount))}
            {channelWindowRange ? ` · ${channelWindowRange}` : ''}
          </span>
        </span>
      </summary>

      <div className="opencode-settings__body">
        {error && (
          <p className="opencode-settings__error" role="alert" data-opencode-error="true">{error}</p>
        )}

        <div className="opencode-settings__toggle-row">
          <div className="settings-item__text">
            <span className="settings-item__label">{copy.useGo}</span>
            <p className="settings-item__description">{copy.useGoHint}</p>
          </div>
          <Switch
            aria-label={copy.useGo}
            data-opencode-use-go="true"
            checked={useGo}
            disabled={busy || savingKey}
            onCheckedChange={(checked) => void handleToggleGo(checked)}
          />
        </div>

        <details className="opencode-settings__sub" data-opencode-section="key">
          <summary>
            <span className="opencode-settings__sub-title">{copy.apiKey}</span>
            <span className="settings-details__value">
              {configured ? `${copy.configured}: ${masked}` : copy.notConfigured}
            </span>
          </summary>
          <div className="opencode-settings__sub-body">
            {credentialClient && credentialStatuses && (
              <CredentialRows client={credentialClient} statuses={credentialStatuses} onStatuses={onCredentialStatuses}
                keys={[OPENCODE_CREDENTIAL_KEY]} disabled={busy} onWriteStateChange={setSavingKey}
                onSaved={() => { void refreshAfterCredentialWrite(); }} onToast={(message, kind) => {
                  if (kind === 'err') setError(message);
                  onToast?.(message, kind);
                }} />
            )}
          </div>
        </details>

        {configured && status && (
          <details className="opencode-settings__sub" data-opencode-section="workspace">
            <summary>
              <span className="opencode-settings__sub-title">{copy.workspace}</span>
              <span className="settings-details__value">
                {me
                  ? `${me.workspace?.name || 'Workspace'}${me.effective_role ? ` · ${copy.role}: ${me.effective_role}` : ''} · ${copy.scopeCount.replace('{count}', String(scopes.length))}`
                  : status.me_error || copy.configured}
              </span>
            </summary>
            <div className="opencode-settings__sub-body" data-opencode-me="true">
              {status.me_error && <p className="opencode-settings__muted">{status.me_error}</p>}
              {me && (
                <>
                  <p className="opencode-settings__me-line">
                    <strong>{me.workspace?.name || 'Workspace'}</strong>
                    {me.effective_role ? ` · ${copy.role}: ${me.effective_role}` : ''}
                    {me.credential?.name ? ` (${me.credential.name})` : ''}
                  </p>
                  {scopes.length > 0 && (
                    <div className="opencode-settings__scopes">
                      {scopes.map((scope) => (
                        <span key={scope} className="opencode-settings__scope-chip">{scope}</span>
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>
          </details>
        )}

        <details className="opencode-settings__sub" data-opencode-section="models">
          <summary>
            <span className="opencode-settings__sub-title">{copy.modelsTitle}</span>
            <span className="settings-details__value">
              {copy.modelsShort.replace('{count}', String(modelCount))}
              {channelWindowRange ? ` · ${channelWindowRange}` : ''} · {useGo ? copy.goLabel : copy.paygLabel}
            </span>
          </summary>
          <div className="opencode-settings__sub-body" data-opencode-models="true">
            <div className="opencode-settings__toolbar">
              <Input
                value={filter}
                data-opencode-model-filter="true"
                placeholder={copy.searchPlaceholder}
                onChange={(event) => setFilter(event.currentTarget.value)}
              />
              <Button
                size="sm"
                variant="outline"
                data-opencode-refresh-models="true"
                disabled={busy || savingKey}
                onClick={() => void loadModels(useGo, true).then(() => onModelsChanged?.())}
              >
                {copy.refreshModels}
              </Button>
            </div>

            {filteredModels.length === 0 ? (
              <p className="opencode-settings__muted">{copy.noModels}</p>
            ) : (
              <div className="opencode-settings__table-wrap">
                <table className="opencode-settings__table">
                  <thead>
                    <tr>
                      <th>{copy.modelCol}</th>
                      <th>{copy.protocolCol}</th>
                      <th>{copy.effortsCol}</th>
                      <th>{copy.contextCol}</th>
                      <th>{copy.quotaCol}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredModels.map((model) => (
                      <tr key={model.id} data-opencode-model-row={model.id}>
                        <td>
                          <div className="opencode-settings__model-name">{model.name}</div>
                          <code className="opencode-settings__model-id">{model.id}</code>
                        </td>
                        <td><code>{model.recommended_api}</code></td>
                        <td>{model.efforts.length ? model.efforts.join(', ') : '—'}</td>
                        <td>{formatContext(resolveProviderContextWindow({
                          context_window: model.context_window ?? undefined,
                          provider_context_windows: model.provider_context_windows,
                        }, 'opencode_http'))}</td>
                        <td>{formatGoQuota(model)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </details>

        {status && configured && (
          <details className="opencode-settings__sub" data-opencode-section="usage">
            <summary>
              <span className="opencode-settings__sub-title">{copy.usageTitle}</span>
              <span className="settings-details__value">
                {totals ? `${range} · ${totals.requests.toLocaleString(locale)} · ${formatUsd(totals.cost_usd)}` : range}
              </span>
            </summary>
            <div className="opencode-settings__sub-body" data-opencode-usage="true">
              <div className="opencode-settings__toolbar">
                <Segmented
                  aria-label={copy.usageTitle}
                  value={range}
                  options={(['7d', '30d', '90d'] as const).map((value) => ({
                    value, label: value, disabled: busy || savingKey,
                  }))}
                  onChange={(value) => {
                    setRange(value);
                    void loadUsage(value);
                  }}
                />
                <Button
                  size="sm"
                  variant="outline"
                  data-opencode-refresh-usage="true"
                  disabled={busy || savingKey}
                  onClick={() => void loadUsage(range)}
                >
                  {copy.refreshUsage}
                </Button>
              </div>

              {usageData?.usage_error ? (
                <p className="opencode-settings__muted" data-opencode-usage-error="true">{usageData.usage_error}</p>
              ) : totals ? (
                <>
                  <dl className="opencode-settings__totals">
                    <div>
                      <dt>{copy.requests}</dt>
                      <dd>{totals.requests.toLocaleString(locale)}</dd>
                    </div>
                    <div>
                      <dt>{copy.tokens}</dt>
                      <dd>{(totals.input_tokens + totals.output_tokens + totals.cache_read_tokens).toLocaleString(locale)}</dd>
                    </div>
                    <div>
                      <dt>{copy.cost}</dt>
                      <dd>{formatUsd(totals.cost_usd)}</dd>
                    </div>
                  </dl>

                  {usageData.usage && usageData.usage.by_model.length > 0 ? (
                    <div className="opencode-settings__table-wrap">
                      <table className="opencode-settings__table">
                        <thead>
                          <tr>
                            <th>{copy.byModel}</th>
                            <th>{copy.requests}</th>
                            <th>{copy.tokens}</th>
                            <th>{copy.cost}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {usageData.usage.by_model.slice(0, 12).map((row) => (
                            <tr key={`${row.provider}:${row.model}`}>
                              <td><code>{row.provider}</code> / <strong>{row.model}</strong></td>
                              <td>{row.requests.toLocaleString(locale)}</td>
                              <td>{(row.input_tokens + row.output_tokens).toLocaleString(locale)}</td>
                              <td>{formatUsd(row.cost_usd)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <p className="opencode-settings__muted">{copy.noUsage}</p>
                  )}
                </>
              ) : null}

              <div className="opencode-settings__budgets" data-opencode-budgets="true">
                <strong className="opencode-settings__subhead">{copy.budgets}</strong>
                {usageData?.budget_error ? (
                  <p className="opencode-settings__muted">{usageData.budget_error}</p>
                ) : usageData && usageData.budget_policies.length > 0 ? (
                  <ul className="opencode-settings__budget-list">
                    {usageData.budget_policies.map((policy, idx) => (
                      <li key={String(policy.id ?? idx)}>{formatBudgetSummary(policy)}</li>
                    ))}
                  </ul>
                ) : (
                  <p className="opencode-settings__muted">{copy.noBudgets}</p>
                )}
              </div>

              <p className="opencode-settings__muted">{copy.noteLimitation}</p>
            </div>
          </details>
        )}
      </div>
    </details>
  );
}
