import './ConfirmCard.css';
import type { Locale } from '../../i18n/messages';
import { ScopeBadge } from '../settings/ScopeBadge';
import { Button } from '../ui/button';
import { MarkdownInline } from '../ui/MarkdownView';
import { PANEL_COPY } from './panelCopy';
import { ASSISTANT_STRINGS } from './strings';
import type { CardAction, CardReceipt, CardView, WorkspaceIdentity } from './types';

export interface ConfirmCardProps {
  card: CardView;
  currentWorkspace: WorkspaceIdentity | null;
  generating: boolean;
  busy?: boolean;
  isPrimary: boolean;
  requestFailed?: boolean;
  awaitingReceipt?: boolean;
  onConfirm(): void;
  onCancel(): void;
  onRefresh(): void;
  language: Locale;
}

function displayValue(value: unknown, unlimitedLabel?: string): string {
  if (value === 0 && unlimitedLabel) return unlimitedLabel;
  if (value === null || value === undefined) return '—';
  return typeof value === 'string' ? value : JSON.stringify(value) ?? String(value);
}

type ReceiptEntry = [label: string, value: unknown];

function receiptFields(value: unknown): CardReceipt {
  return value !== null && typeof value === 'object' ? value as CardReceipt : {};
}

function receiptEntries(action: CardAction, receipt: CardReceipt, language: Locale): ReceiptEntry[] {
  const copy = ASSISTANT_STRINGS[language].receipt;
  switch (action) {
    case 'set_project_approval_policy': {
      const { gates } = receiptFields(receiptFields(receipt.policies).approval_policy);
      const effectiveGates = Array.isArray(gates) && gates.every((gate) => typeof gate === 'string') ? gates.join(', ') : undefined;
      return [[copy.approvalGates, effectiveGates]];
    }
    case 'set_project_limits': {
      const limits = receiptFields(receipt.limits);
      return [
        [copy.maxInvocations, limits.max_invocations],
        [copy.maxModelMinutes, limits.max_model_minutes],
        [copy.maxReportedCost, limits.max_reported_cost_usd],
      ];
    }
    case 'set_role_model': {
      const role = receiptFields(receipt.role);
      return [[copy.role, receipt.role_name], [copy.provider, role.provider], [copy.model, role.model]];
    }
    case 'suggest_signoff_annotation': {
      const { path, start, end } = receiptFields(receipt.draft);
      return [[copy.file, path], [copy.lines, start === end ? start : `${start}-${end}`]];
    }
  }
  const { scan } = receipt;
  const toolsChecked = scan !== null && typeof scan === 'object' && 'drivers' in scan && Array.isArray(scan.drivers)
    ? scan.drivers.length : undefined;
  const checkResult = typeof receipt.ok === 'boolean' ? (receipt.ok ? copy.ready : copy.checkFailed) : undefined;
  // The preview already shows the changes. Summarize the result without dumping the full REST response.
  return [
    [copy.budgetProfile, receipt.budget_profile],
    [copy.workspace, receipt.path],
    [copy.branch, receipt.branch],
    [copy.run, receipt.run_id],
    [copy.runStatus, receipt.status],
    [copy.policyVersion, receipt.version],
    [copy.daemonPid, receipt.daemon_pid],
    [copy.checkResult, checkResult],
    [copy.detail, receipt.detail],
    [copy.toolsChecked, toolsChecked],
  ];
}

// The memory API returns its code plus an English error, but a card keeps only the latter.
const SAVE_MEMORY_FAILURE_CODES: Readonly<Record<string, keyof typeof ASSISTANT_STRINGS.en.errors>> = {
  SECRET_DETECTED: 'SECRET_DETECTED',
  'Remove the suspected secret before saving the memory item': 'SECRET_DETECTED',
};

function failureText(action: CardAction, reason: string, language: Locale): string {
  if (reason === 'LOCAL_DESKTOP_ONLY') return ASSISTANT_STRINGS[language].localDesktopOnly;
  const { errors } = ASSISTANT_STRINGS[language];
  const code = action === 'save_memory' ? SAVE_MEMORY_FAILURE_CODES[reason] ?? reason : reason;
  return Object.hasOwn(errors, code) ? errors[code as keyof typeof errors] : code;
}

function ReceiptSummary({ action, receipt, language, unlimitedLabel }: {
  action: CardAction; receipt: CardReceipt; language: Locale; unlimitedLabel?: string;
}) {
  const entries = receiptEntries(action, receipt, language)
    .filter(([, value]) => (typeof value === 'string' && value.trim()) || typeof value === 'number');
  if (!entries.length) return null;
  return (
    <dl className="assistant-confirm-card__receipt">
      {entries.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{displayValue(value, unlimitedLabel)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** One backend-built action preview. The card owns no transport state; callbacks come from the panel. */
export function ConfirmCard({
  card,
  currentWorkspace,
  generating,
  busy = false,
  isPrimary,
  requestFailed,
  awaitingReceipt,
  onConfirm,
  onCancel,
  onRefresh,
  language,
}: ConfirmCardProps) {
  const copy = ASSISTANT_STRINGS[language];
  const title = copy.actionLabels[card.action];
  const unlimitedLabel = card.action === 'set_project_limits' ? copy.unlimited : undefined;
  // The first save_memory row carries the full text to save, including its line breaks.
  const memoryTextIndex = card.action === 'save_memory' ? 0 : -1;
  const sameWorkspace = currentWorkspace?.path === card.workspacePath;
  const statusText = card.status === 'pending' ? null : copy[card.status];
  const pending = card.status === 'pending';
  const executing = card.status === 'executing';
  const primary = pending && isPrimary;
  const disabled = generating || busy || executing;
  const retryConfirmation = pending && awaitingReceipt;

  return (
    <article className="assistant-confirm-card" aria-label={title} aria-busy={executing || undefined} data-card-status={card.status}>
      <header className="assistant-confirm-card__header">
        <h3 className="assistant-confirm-card__title">{title}</h3>
        {card.scope === 'run' ? (
          <span className="assistant-confirm-card__scope-badge" data-scope="run">{copy.thisRunOnly}</span>
        ) : <ScopeBadge scope={card.scope} />}
      </header>

      {card.rows.length ? (
        <table className="assistant-confirm-card__table">
          <thead>
            <tr>
              <th scope="col">{copy.change}</th>
              <th scope="col">{copy.before}</th>
              <th scope="col">{copy.after}</th>
            </tr>
          </thead>
          <tbody>
            {card.rows.map((row, index) => (
              <tr key={index}>
                <th scope="row">{row.label}</th>
                <td>{displayValue(row.before, unlimitedLabel)}</td>
                <td className={index === memoryTextIndex ? 'assistant-confirm-card__memory-text' : undefined}>
                  {displayValue(row.after, unlimitedLabel)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}

      {card.notes.length ? (
        <ul className="assistant-confirm-card__notes">
          {card.notes.map((note, index) => (
            <li key={index}><MarkdownInline text={note} locale={language} /></li>
          ))}
        </ul>
      ) : null}

      {card.afterRepoRead && card.relaxing ? (
        <p className="assistant-confirm-card__hint" data-hint="after-repo-read">{copy.afterRepoReadHint}</p>
      ) : null}

      {statusText ? (
        <p className="assistant-confirm-card__status" role="status" data-card-state={card.status}>{statusText}</p>
      ) : null}

      {card.status === 'failed' && card.reason ? (
        <p className="assistant-confirm-card__reason">{failureText(card.action, card.reason, language)}</p>
      ) : null}

      {card.status === 'executed' && card.receipt ? (
        <ReceiptSummary action={card.action} receipt={card.receipt} language={language} unlimitedLabel={unlimitedLabel} />
      ) : null}

      {card.status === 'stale' && !sameWorkspace ? (
        <p className="assistant-confirm-card__hint" data-hint="workspace-switched">
          {copy.workspaceSwitchedHint.replace('{project}', () => card.workspacePath)}
        </p>
      ) : null}

      {retryConfirmation || requestFailed ? (
        <p className="assistant-confirm-card__reason" role="alert">{retryConfirmation ? copy.confirmationUnknown : copy.requestFailed}</p>
      ) : null}

      {pending || executing ? (
        <div className="assistant-confirm-card__actions">
          <Button variant={primary ? 'default' : 'outline'} primary={primary} size="sm" disabled={disabled} onClick={onConfirm}>
            {PANEL_COPY[language].execute}
          </Button>
          <Button variant="outline" size="sm" disabled={disabled} onClick={onCancel}>{copy.cancel}</Button>
        </div>
      ) : null}

      {card.status === 'stale' && sameWorkspace ? (
        <div className="assistant-confirm-card__actions">
          <Button variant="outline" size="sm" disabled={disabled} onClick={onRefresh}>{copy.refreshPreview}</Button>
        </div>
      ) : null}
    </article>
  );
}
