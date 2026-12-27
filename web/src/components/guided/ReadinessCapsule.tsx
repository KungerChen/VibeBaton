import './ReadinessCapsule.css';
import { CircleCheck, CircleX, LoaderCircle, RefreshCw, TriangleAlert } from 'lucide-react';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import { launchReadiness, type LaunchReadinessItem, type LaunchReadinessResult } from './launchReadiness';
import type { WorkspaceReadiness } from './GuidedSetupStep';
import { activeProviderQuotas, formatQuotaPillText, type QuotaRowInput } from './QuotaStatus';

type NonQuotaReason = Exclude<LaunchReadinessItem, { code: 'cooldown' }>;

function reasonText(item: NonQuotaReason, locale: Locale): string {
  const copy = MESSAGES[locale].guided.m3.readiness;
  if (item.code === 'check_failed') return copy.checkFailed;
  if (item.code === 'launch_blocked') return copy.launchBlocked.replace('{reason}', item.message);
  if (item.code === 'tools_unavailable') {
    return copy.toolsUnavailable.replace(
      '{tools}',
      item.providers.map(formatProviderDisplay).join(locale === 'zh' ? '、' : ', '),
    );
  }
  return { no_git: copy.noGit, no_commits: copy.noCommits, no_team: copy.noTeam }[item.code];
}

function resultReasonTexts(result: LaunchReadinessResult, locale: Locale): string[] {
  return result.items.flatMap((item) => item.code === 'cooldown' ? [] : [reasonText(item, locale)]);
}

/** One plain line per reason; a check that could not run is its own blocking reason. */
export function readinessReasonTexts(readiness: WorkspaceReadiness | null, failed: boolean, locale: Locale): string[] {
  return resultReasonTexts(launchReadiness({
    readiness, failed, checking: false, nowSec: 0, requiredProviders: [],
  }), locale);
}

const ICONS = { ready: CircleCheck, partial: TriangleAlert, blocked: CircleX, cooldown: TriangleAlert, checking: LoaderCircle };

export interface ReadinessCapsuleProps {
  launchResult?: LaunchReadinessResult;
  locale: Locale;
  readiness?: WorkspaceReadiness | null;
  /** The last check could not run, so nothing confirms the folder and tools: shown as blocked. */
  failed?: boolean;
  checking?: boolean;
  retry?: string;
  status?: string;
  workspacePath: string | null;
  /** Whether the Workspace & Tools wizard is showing. */
  expanded: boolean;
  quotas?: readonly QuotaRowInput[] | null;
  nowSec?: number;
  onToggle(): void;
  onRefresh(): void;
}

/** The workbench's readiness pill: state in words and an icon, the reasons, and the folder it checked. */
export function ReadinessCapsule({
  launchResult, retry, status, locale, readiness = null, failed = false, checking = false, workspacePath, expanded, quotas, nowSec, onToggle, onRefresh,
}: ReadinessCapsuleProps) {
  const copy = MESSAGES[locale].guided.m3.readiness;
  const quotaNow = nowSec ?? Math.floor(Date.now() / 1000);
  // Older callers still work, but resolve through the same readiness contract as the workbench.
  const result = launchResult ?? launchReadiness({
    readiness, failed, checking, quotas, nowSec: quotaNow,
    requiredProviders: activeProviderQuotas(quotas, quotaNow).map((entry) => entry.provider),
  });
  const state = result.state;
  const Icon = ICONS[state];
  const reasons = resultReasonTexts(result, locale).join(locale === 'zh' ? '；' : '; ');
  const activeQuotas = result.items.flatMap((item) => item.code === 'cooldown' ? [item.quota] : []);
  // The full path stays in the tooltip (and in the panel this opens); the pill has room for the folder name only.
  const folder = workspacePath?.split(/[\\/]/).filter(Boolean).at(-1);
  const title = [copy.panelTitle, state === 'ready' || state === 'checking' ? '' : copy[state], reasons, workspacePath]
    .filter(Boolean).join('\n');
  const checkFailed = result.items.some((item) => item.code === 'check_failed');
  return (
    <div className="readiness-capsule" data-state={state} data-pending-count={result.pendingCount}
      data-failed={checkFailed || undefined}>
      <button type="button" className="readiness-capsule__pill" aria-expanded={expanded} title={title} onClick={onToggle}>
        <Icon className="readiness-capsule__icon" size={14} aria-hidden="true" />
        <span className="readiness-capsule__label">{retry ? status : result.pendingCount > 0
          ? MESSAGES[locale].guided.workbench.issueCount.replace('{count}', String(result.pendingCount)) : copy[state]}</span>
        {reasons ? <span className="readiness-capsule__reason">{reasons}</span> : null}
        {folder ? <span data-term-skip="true" className="readiness-capsule__folder">{folder}</span> : null}
      </button>
      {activeQuotas.length > 0 ? (
        <div className="readiness-capsule__quotas" data-field="provider-quotas">
          {activeQuotas.map((entry) => (
            <span
              key={entry.provider}
              className="readiness-capsule__quota-pill"
              data-provider={entry.provider}
              data-quota-kind={entry.kind}
              title={entry.summary || undefined}
            >
              {formatQuotaPillText(entry, locale, quotaNow)}
            </span>
          ))}
        </div>
      ) : null}
      <button type="button" className="readiness-capsule__refresh" aria-label={retry ? `${status} ${copy.refresh}` : copy.refresh} title={copy.refresh}
        data-retry-wait={retry} disabled={!retry && (checking || state === 'checking')} onClick={onRefresh}>
        <RefreshCw size={13} aria-hidden="true" />{copy.refresh}
      </button>
    </div>
  );
}
