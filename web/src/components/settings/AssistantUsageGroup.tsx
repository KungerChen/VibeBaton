import { useEffect, useState } from 'react';
import { useI18n } from '../../i18n';
import { formatProviderDisplay } from '../../i18n/presets';
import type { AssistantApiClient } from '../assistant/api';
import { formatDollars, formatTokenCount } from '../assistant/strings';
import type { AssistantUsage } from '../assistant/types';
import { Segmented } from '../ui/Segmented';
import { SETTINGS_COPY } from './copy';
import { SettingsGroup, SettingsLoadState } from './SettingsLayout';

const RANGES = ['7', '30', 'all'] as const;
type Range = (typeof RANGES)[number];
const SHOWN = 6;

/** What the assistant used in every project on this computer, model by model. */
export function AssistantUsageGroup({ client, version }: { client: Pick<AssistantApiClient, 'getUsage'>; /** Changes after a billed request. */ version: number }) {
  const { locale } = useI18n();
  const copy = SETTINGS_COPY[locale].usage;
  const [range, setRange] = useState<Range>('30');
  const [usage, setUsage] = useState<AssistantUsage | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [all, setAll] = useState(false);
  useEffect(() => {
    let active = true;
    setFailed(false);
    client.getUsage(range === 'all' ? undefined : Number(range)).then((next) => { if (active) setUsage(next); }, () => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [client, range, version, attempt]);
  const models = usage?.models ?? [];
  const most = Math.max(1, ...models.map((row) => row.input_tokens + row.output_tokens));
  const cost = (value: number, calls: number, missing: number) => missing === calls ? '—' : formatDollars(value, locale);
  const count = (value: number) => <span title={value.toLocaleString(locale)}>{formatTokenCount(value, locale)}</span>;
  return <SettingsGroup title={copy.title} scope="device" note={copy.note}>
    <div className="settings-item usage-head">
      <dl className="usage-totals">
        {([['calls', usage?.calls.toLocaleString(locale)], ['tokens', usage && count(usage.tokens)],
          ['cost', usage && cost(usage.reported_cost_usd, usage.calls, usage.unreported_calls)]] as const)
          .map(([key, value]) => <div key={key}><dt>{copy[key]}</dt><dd data-assistant-usage={key}>{value ?? '—'}</dd></div>)}
      </dl>
      <Segmented<Range> aria-label={copy.range} value={range} onChange={setRange} options={RANGES.map((value) => ({ value, label: copy.ranges[value] }))} />
    </div>
    {!usage ? <SettingsLoadState failed={failed} onRetry={() => setAttempt((value) => value + 1)} />
      : !models.length ? <p className="settings-placeholder">{copy.empty}</p>
        : <table className="usage-table">
          <thead><tr>{(['model', 'calls', 'input', 'output', 'cost'] as const).map((key) => <th key={key} scope="col">{copy[key]}</th>)}</tr></thead>
          <tbody>{(all ? models : models.slice(0, SHOWN)).map((row) => {
            const tokens = row.input_tokens + row.output_tokens;
            return <tr key={`${row.provider}/${row.model}`} data-usage-model={row.model} title={copy.rowTitle.replace('{tokens}', tokens.toLocaleString(locale)).replace('{missing}', String(row.unreported_calls))}>
              <th scope="row"><span>{row.model || copy.unknown}</span><small>{row.provider === 'custom' ? SETTINGS_COPY[locale].providers.custom : formatProviderDisplay(row.provider)}</small>
                <i aria-hidden="true" className="usage-table__bar"><i style={{ width: `${Math.max(1, tokens / most * 100)}%` }} /></i></th>
              <td>{row.calls.toLocaleString(locale)}</td><td>{count(row.input_tokens)}</td><td>{count(row.output_tokens)}</td>
              <td>{cost(row.reported_cost_usd, row.calls, row.unreported_calls)}</td>
            </tr>;
          })}</tbody>
        </table>}
    {models.length > SHOWN && <button type="button" className="usage-more" aria-expanded={all} onClick={() => setAll(!all)}>
      {all ? copy.less : copy.more.replace('{count}', String(models.length - SHOWN))}</button>}
  </SettingsGroup>;
}
