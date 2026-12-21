import './ReadinessCapsule.css';
import { CircleCheck, CircleX, LoaderCircle, RefreshCw, TriangleAlert } from 'lucide-react';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { formatProviderDisplay } from '../../i18n/presets';
import type { LaunchReadinessResult } from './launchReadiness';
import type { WorkspaceReadiness } from './GuidedSetupStep';
import { activeProviderQuotas, formatQuotaPillText, type QuotaRowInput } from './QuotaStatus';

/** One plain line per reason; a check that could not run is its own blocking reason. */
export function readinessReasonTexts(readiness: WorkspaceReadiness | null, failed: boolean, locale: Locale): string[] {
  const copy = MESSAGES[locale].guided.m3.readiness;
  if (failed) return [copy.checkFailed];
  return (readiness?.reasons ?? []).map((reason) => reason.code === 'tools_unavailable'
    ? copy.toolsUnavailable.replace('{tools}', reason.providers.map(formatProviderDisplay).join(locale === 'zh' ? '、' : ', '))
    : { no_git: copy.noGit, no_commits: copy.noCommits, no_team: copy.noTeam }[reason.code]);
}

const ICONS = { ready: CircleCheck, partial: TriangleAlert, blocked: CircleX, cooldown: TriangleAlert, checking: LoaderCircle };

export interface ReadinessCapsuleProps {
  launchResult?: LaunchReadinessResult;
  locale: Locale;
  readiness: WorkspaceReadiness | null;
  /** The last check could not run, so nothing confirms the folder and tools: shown as blocked. */
  failed: boolean;
  checking: boolean;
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
  launchResult, locale, readiness, failed, checking, workspacePath, expanded, quotas, nowSec, onToggle, onRefresh,
}: ReadinessCapsuleProps) {
  const copy = MESSAGES[locale].guided.m3.readiness;
  const state = launchResult?.state ?? (failed ? 'blocked' : readiness?.state ?? 'checking');
  const Icon = ICONS[state];
  const reasons = readinessReasonTexts(readiness, failed, locale).join(locale === 'zh' ? '；' : '; ');
  const quotaNow = nowSec ?? Math.floor(Date.now() / 1000);
  const activeQuotas = launchResult
    ? launchResult.items.flatMap(item => item.code === 'cooldown' ? [item.quota] : [])
    : activeProviderQuotas(quotas, quotaNow);
  return (
    <div className="readiness-capsule" data-state={state} data-pending-count={launchResult?.pendingCount} data-failed={failed || undefined}>
      <button type="button" className="readiness-capsule__pill" aria-expanded={expanded} title={copy.panelTitle} onClick={onToggle}>
        <Icon className="readiness-capsule__icon" size={14} aria-hidden="true" />
        <span className="readiness-capsule__label">{copy[state]}</span>
        {launchResult && <span>{copy.pendingCount.replace('{count}', String(launchResult.pendingCount))}</span>}
        {reasons ? <span className="readiness-capsule__reason">{reasons}</span> : null}
        {workspacePath ? <code data-term-skip="true" className="readiness-capsule__path">{workspacePath}</code> : null}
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
      <button type="button" className="readiness-capsule__refresh" aria-label={copy.refresh} title={copy.refresh}
        disabled={checking} onClick={onRefresh}>
        <RefreshCw size={13} aria-hidden="true" />
      </button>
    </div>
  );
}
