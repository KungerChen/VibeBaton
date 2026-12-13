import './LogsTab.css';
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { Trash2 } from 'lucide-react';
import type { Locale } from '../../i18n/messages';
import { Button } from '../ui/button';
import { MarkdownView, stripInlineMarkdown } from '../ui/MarkdownView';
import { assistantApi, type AssistantApiClient } from './api';
import { ASSISTANT_STRINGS } from './strings';
import type { CardScope, CardStatus, LogRecord, LogSession, WorkspaceIdentity } from './types';

export type LogsTabClient = Pick<AssistantApiClient, 'fetchLogs' | 'fetchLog' | 'deleteLog' | 'deleteLogRecord'>;

export interface LogsTabProps {
  locale: Locale;
  client?: LogsTabClient;
  expectedWorkspace?: WorkspaceIdentity;
  /** Receives the session IDs ticked for export whenever the selection changes. */
  onSelectionChange?(sessionIds: readonly string[]): void;
}

function formatTimestamp(value: string, locale: Locale): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(locale === 'zh' ? 'zh-CN' : 'en-US', {
    dateStyle: 'medium',
    timeStyle: 'short',
  });
}

function newestFirst(sessions: readonly LogSession[]): LogSession[] {
  return [...sessions].sort((left, right) => Date.parse(right.updated_at) - Date.parse(left.updated_at));
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return '—';
  return typeof value === 'string' ? value : JSON.stringify(value) ?? String(value);
}

/** Remounting on this key drops every list, detail and selection field from the old workspace. */
function workspaceKey(workspace: WorkspaceIdentity | undefined): string {
  return workspace ? `${workspace.path}\u0000${workspace.generation}` : '';
}

/**
 * Project chat logs: sessions newest first, each record type in its own style. Deleting a
 * whole conversation asks for confirmation; deleting one message applies immediately.
 * Selected sessions are reported to the drawer so the export bar can include them.
 */
export function LogsTab(props: LogsTabProps) {
  const key = workspaceKey(props.expectedWorkspace);
  const previousKey = useRef(key);
  useEffect(() => {
    if (previousKey.current === key) return;
    previousKey.current = key;
    props.onSelectionChange?.([]);
  }, [key, props.onSelectionChange]);
  return <LogsTabContent key={key} {...props} />;
}

function LogsTabContent({ locale, client = assistantApi, expectedWorkspace, onSelectionChange }: LogsTabProps) {
  const copy = ASSISTANT_STRINGS[locale];
  const logs = copy.logs;
  const drawer = copy.memoryDrawer;
  const [sessions, setSessions] = useState<LogSession[] | null>(null);
  const [sessionsFailed, setSessionsFailed] = useState(false);
  const [sessionsRevision, setSessionsRevision] = useState(0);
  const [openSessionId, setOpenSessionId] = useState<string | null>(null);
  const [records, setRecords] = useState<LogRecord[] | null>(null);
  const [recordsFailed, setRecordsFailed] = useState(false);
  const [recordsRevision, setRecordsRevision] = useState(0);
  const [confirmingDelete, setConfirmingDelete] = useState<string | null>(null);
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set<string>());
  const [deleting, setDeleting] = useState(false);
  const [actionFailed, setActionFailed] = useState(false);
  const selectedRef = useRef(selected);
  const selectionListener = useRef(onSelectionChange);
  selectionListener.current = onSelectionChange;
  const alive = useRef(false);

  // Layout cleanup runs in the same commit that unmounts this workspace, before a late
  // delete response can report into the replacement workspace's selection.
  useLayoutEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  function applySelection(next: ReadonlySet<string>) {
    selectedRef.current = next;
    setSelected(next);
    selectionListener.current?.([...next]);
  }

  /** Drop ticked sessions that no longer exist after a refresh, so they cannot be exported. */
  function retainSelectedSessions(list: readonly LogSession[]) {
    const current = selectedRef.current;
    if (current.size === 0) return;
    const present = new Set(list.map((session) => session.session_id));
    const next = new Set([...current].filter((sessionId) => present.has(sessionId)));
    if (next.size === current.size) return;
    applySelection(next);
  }

  useEffect(() => {
    let active = true;
    setSessionsFailed(false);
    client.fetchLogs(expectedWorkspace).then((list) => {
      if (!active) return;
      const newest = newestFirst(list);
      setSessions(newest);
      retainSelectedSessions(newest);
    }).catch(() => {
      if (!active) return;
      setSessions((current) => current ?? []);
      setSessionsFailed(true);
    });
    return () => { active = false; };
  }, [client, expectedWorkspace, sessionsRevision]);

  useEffect(() => {
    if (openSessionId === null) {
      setRecords(null);
      setRecordsFailed(false);
      return;
    }
    let active = true;
    setRecords(null);
    setRecordsFailed(false);
    client.fetchLog(openSessionId, expectedWorkspace).then((list) => {
      if (active) setRecords(list);
    }).catch(() => {
      if (!active) return;
      setRecords([]);
      setRecordsFailed(true);
    });
    return () => { active = false; };
  }, [client, expectedWorkspace, openSessionId, recordsRevision]);

  function toggleSession(sessionId: string, checked: boolean) {
    const next = new Set(selectedRef.current);
    if (checked) next.add(sessionId);
    else next.delete(sessionId);
    applySelection(next);
  }

  function showSession(sessionId: string) {
    setConfirmingDelete(null);
    setActionFailed(false);
    setOpenSessionId(sessionId);
  }

  function backToSessions() {
    setOpenSessionId(null);
    setConfirmingDelete(null);
    setActionFailed(false);
    setSessionsRevision((value) => value + 1);
  }

  async function removeSession(sessionId: string) {
    if (deleting) return;
    setDeleting(true);
    setActionFailed(false);
    try {
      await client.deleteLog(sessionId, expectedWorkspace);
      if (!alive.current) return;
      // Read the live set: another session may have been ticked while the request was in flight.
      if (selectedRef.current.has(sessionId)) {
        const next = new Set(selectedRef.current);
        next.delete(sessionId);
        applySelection(next);
      }
      setConfirmingDelete((value) => (value === sessionId ? null : value));
      setOpenSessionId((value) => (value === sessionId ? null : value));
      setSessionsRevision((value) => value + 1);
    } catch {
      if (alive.current) setActionFailed(true);
    } finally {
      if (alive.current) setDeleting(false);
    }
  }

  async function removeRecord(recordId: string) {
    if (openSessionId === null || deleting) return;
    const sessionId = openSessionId;
    setDeleting(true);
    setActionFailed(false);
    try {
      await client.deleteLogRecord(sessionId, recordId, expectedWorkspace);
      if (!alive.current) return;
      setRecordsRevision((value) => value + 1);
      setSessionsRevision((value) => value + 1);
    } catch {
      if (alive.current) setActionFailed(true);
    } finally {
      if (alive.current) setDeleting(false);
    }
  }

  function renderConfirm(sessionId: string) {
    return (
      <div className="assistant-logs__confirm" role="group" aria-label={logs.confirmDeleteSession}>
        <p>{logs.confirmDeleteSession}</p>
        <div className="assistant-logs__confirm-actions">
          <Button
            variant="outline"
            size="sm"
            data-confirm-delete="true"
            disabled={deleting}
            onClick={() => { void removeSession(sessionId); }}
          >
            {copy.confirm}
          </Button>
          <Button variant="ghost" size="sm" disabled={deleting} onClick={() => setConfirmingDelete(null)}>
            {copy.cancel}
          </Button>
        </div>
      </div>
    );
  }

  function renderRecord(record: LogRecord): ReactNode {
    switch (record.role) {
      case 'user':
        return <p className="assistant-logs__text">{record.text ?? ''}</p>;
      case 'assistant':
        return (
          <div className="assistant-logs__markdown" data-markdown="block">
            <MarkdownView markdown={record.text ?? ''} locale={locale} breaks />
          </div>
        );
      case 'card': {
        const card = record.card;
        if (!card) return null;
        const statusLabels: Partial<Record<CardStatus, string>> = {
          executing: copy.executing,
          executed: copy.executed,
          failed: copy.failed,
          dismissed: copy.dismissed,
          stale: copy.stale,
        };
        const status = statusLabels[card.status] ?? null;
        const scope = {
          project: copy.projectDefault,
          run: copy.thisRunOnly,
          device: copy.deviceOnly,
        } satisfies Record<CardScope, string>;
        return (
          <>
            <p className="assistant-logs__card-title">
              <span>{copy.actionLabels[card.action]}</span>
              <span className="assistant-logs__card-scope">{scope[card.scope]}</span>
              {status ? <span className="assistant-logs__record-status" data-status={card.status}>{status}</span> : null}
            </p>
            {card.rows.length ? (
              <dl className="assistant-logs__card-rows">
                {card.rows.map((row, index) => (
                  <div className="assistant-logs__card-row" key={index}>
                    <dt>{row.label}</dt>
                    <dd>
                      {displayValue(row.before)} <span aria-hidden="true">→</span> {displayValue(row.after)}
                    </dd>
                  </div>
                ))}
              </dl>
            ) : null}
            {card.reason ? <p className="assistant-logs__record-reason">{card.reason}</p> : null}
          </>
        );
      }
      case 'boundary':
        return (
          <p className="assistant-logs__reference">
            {record.code ? <code className="assistant-logs__code">{record.code}</code> : null}
            {record.route ? <span>{record.route}</span> : null}
          </p>
        );
      case 'navigate':
        return (
          <p className="assistant-logs__reference">
            {record.route ? <code className="assistant-logs__code">{record.route}</code> : null}
          </p>
        );
    }
  }

  function renderSessions() {
    if (sessions === null) {
      return <p className="assistant-logs__loading" role="status">{drawer.loading}</p>;
    }
    if (sessionsFailed) {
      return (
        <div className="assistant-logs__failure" role="alert">
          <p className="assistant-logs__error">{drawer.loadFailed}</p>
          <Button variant="outline" size="sm" onClick={() => setSessionsRevision((value) => value + 1)}>
            {drawer.retry}
          </Button>
        </div>
      );
    }
    if (sessions.length === 0) {
      return <p className="assistant-logs__empty" role="status">{logs.empty}</p>;
    }
    return (
      <ul className="assistant-logs__sessions">
        {sessions.map((session) => {
          const date = formatTimestamp(session.updated_at, locale);
          const sessionLabel = logs.session.replace('{date}', date);
          const count = logs.count.replace('{count}', String(session.message_count));
          return (
            <li className="assistant-logs__session" key={session.session_id} data-session-row={session.session_id}>
              <input
                type="checkbox"
                className="assistant-logs__select"
                data-session-id={session.session_id}
                aria-label={`${logs.select} ${sessionLabel}`}
                checked={selected.has(session.session_id)}
                onChange={(event) => toggleSession(session.session_id, event.currentTarget.checked)}
              />
              <button
                type="button"
                className="assistant-logs__session-open"
                data-session-id={session.session_id}
                title={logs.view}
                onClick={() => showSession(session.session_id)}
              >
                <span className="assistant-logs__session-head">
                  <time className="assistant-logs__time" dateTime={session.updated_at}>{date}</time>
                  <span className="assistant-logs__count">{count}</span>
                </span>
                {session.preview ? <span className="assistant-logs__preview">{stripInlineMarkdown(session.preview)}</span> : null}
              </button>
              {confirmingDelete === session.session_id ? renderConfirm(session.session_id) : (
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={`${logs.deleteSession} ${sessionLabel}`}
                  data-delete-session={session.session_id}
                  onClick={() => {
                    setActionFailed(false);
                    setConfirmingDelete(session.session_id);
                  }}
                >
                  <Trash2 size={16} strokeWidth={1.5} aria-hidden="true" />
                </Button>
              )}
            </li>
          );
        })}
      </ul>
    );
  }

  function renderDetail() {
    if (openSessionId === null) return null;
    const sessionId = openSessionId;
    const activeSession = sessions?.find((session) => session.session_id === sessionId);
    const date = activeSession ? formatTimestamp(activeSession.updated_at, locale) : '';
    const sessionLabel = activeSession ? logs.session.replace('{date}', date) : sessionId;
    return (
      <div className="assistant-logs__detail" data-open-session={sessionId}>
        <div className="assistant-logs__detail-head">
          <Button variant="ghost" size="sm" onClick={backToSessions}>{logs.back}</Button>
          <Button
            variant="ghost"
            size="sm"
            aria-label={`${logs.deleteSession} ${sessionLabel}`}
            data-delete-session={sessionId}
            onClick={() => {
              setActionFailed(false);
              setConfirmingDelete(sessionId);
            }}
          >
            <Trash2 size={16} strokeWidth={1.5} aria-hidden="true" />
            <span>{logs.deleteSession}</span>
          </Button>
        </div>
        {activeSession ? (
          <p className="assistant-logs__detail-meta">
            <time className="assistant-logs__time" dateTime={activeSession.updated_at}>{date}</time>
            <span className="assistant-logs__count">
              {logs.count.replace('{count}', String(activeSession.message_count))}
            </span>
          </p>
        ) : null}
        {confirmingDelete === sessionId ? renderConfirm(sessionId) : null}
        {records === null ? (
          <p className="assistant-logs__loading" role="status">{drawer.loading}</p>
        ) : recordsFailed ? (
          <div className="assistant-logs__failure" role="alert">
            <p className="assistant-logs__error">{drawer.loadFailed}</p>
            <Button variant="outline" size="sm" onClick={() => setRecordsRevision((value) => value + 1)}>
              {drawer.retry}
            </Button>
          </div>
        ) : records.length === 0 ? (
          <p className="assistant-logs__empty" role="status">{logs.emptySession}</p>
        ) : (
          <ol className="assistant-logs__records">
            {records.map((record) => (
              <li
                className={`assistant-logs__record assistant-logs__record--${record.role}`}
                data-role={record.role}
                key={record.id}
              >
                <div className="assistant-logs__record-head">
                  <span className="assistant-logs__role">{logs.roles[record.role]}</span>
                  <time className="assistant-logs__time" dateTime={record.at}>
                    {formatTimestamp(record.at, locale)}
                  </time>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label={logs.deleteRecord}
                    data-record-id={record.id}
                    disabled={deleting}
                    onClick={() => { void removeRecord(record.id); }}
                  >
                    <Trash2 size={16} strokeWidth={1.5} aria-hidden="true" />
                  </Button>
                </div>
                {renderRecord(record)}
              </li>
            ))}
          </ol>
        )}
      </div>
    );
  }

  return (
    <div className="assistant-logs">
      {actionFailed ? <p className="assistant-logs__error" role="alert">{copy.requestFailed}</p> : null}
      {openSessionId === null ? renderSessions() : renderDetail()}
    </div>
  );
}
