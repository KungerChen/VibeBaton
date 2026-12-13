import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { ApiError } from '../../api/client';
import type { Locale } from '../../i18n/messages';
import { sameWorkspace, type WorkspaceIdentity } from '../../lib/workspaceEvents';
import { Button } from '../ui/button';
import { Textarea } from '../ui/input';
import { MarkdownAuto } from '../ui/MarkdownAuto';
import { assistantApi, type AssistantApiClient } from './api';
import { ASSISTANT_STRINGS } from './strings';
import type {
  AssistantDataErrorCode, MemoryItem, MemoryOverview, PatchMemoryRequest,
} from './types';
import './MemoryTab.css';

export const MEMORY_CONTENT_LIMIT = 2000;

type MemoryClient = Pick<AssistantApiClient,
  'fetchMemory' | 'addMemory' | 'patchMemory' | 'deleteMemory' | 'deleteMemories' | 'clearMemory'>;

type MemoryError = AssistantDataErrorCode | 'REQUEST_FAILED';
type MemoryCopy = (typeof ASSISTANT_STRINGS)[Locale];

const DATA_ERROR_CODES: readonly AssistantDataErrorCode[] = [
  'MEMORY_CHANGED', 'WORKSPACE_CHANGED', 'PROFILE_PATH_UNAVAILABLE', 'SECRET_DETECTED',
  'MEMORY_FULL', 'EMPTY_SELECTION', 'EXPORT_TOO_LARGE', 'MODE_MISMATCH',
];

export interface MemoryTabProps {
  locale: Locale;
  client?: MemoryClient;
  /** Binds every read and write to the project the drawer opened for. */
  workspace?: WorkspaceIdentity;
  /** Reports the IDs of selected entries still present in the list. */
  onSelectionChange?(memoryIds: readonly string[]): void;
}

function characterCount(value: string): number {
  return Array.from(value).length;
}

function fill(template: string, values: Readonly<Record<string, string | number>>): string {
  return template.replace(/\{(\w+)\}/g, (placeholder, key: string) =>
    (key in values ? String(values[key]) : placeholder));
}

function errorCode(cause: unknown): MemoryError {
  if (cause instanceof ApiError) {
    const code = cause.code as AssistantDataErrorCode | undefined;
    if (code && DATA_ERROR_CODES.includes(code)) return code;
  }
  return 'REQUEST_FAILED';
}

function errorMessage(code: MemoryError, copy: MemoryCopy): string {
  return code === 'REQUEST_FAILED' ? copy.requestFailed : copy.errors[code];
}

// Reading the list is a local request, not an assistant turn, so a plain failure says so.
function loadErrorMessage(code: MemoryError, copy: MemoryCopy): string {
  return code === 'REQUEST_FAILED' ? copy.memoryDrawer.loadFailed : copy.errors[code];
}

interface EditingMemory {
  item: MemoryItem;
  content: string;
}

export function MemoryTab({ locale, client = assistantApi, workspace, onSelectionChange }: MemoryTabProps) {
  const copy = ASSISTANT_STRINGS[locale];
  const id = useId();
  const editRef = useRef<HTMLTextAreaElement>(null);
  const [overview, setOverview] = useState<MemoryOverview | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<MemoryError | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [draft, setDraft] = useState('');
  const [draftTouched, setDraftTouched] = useState(false);
  const [addError, setAddError] = useState<MemoryError | null>(null);
  const [editing, setEditing] = useState<EditingMemory | null>(null);
  const [editError, setEditError] = useState<MemoryError | null>(null);
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set<string>());
  const [clearTarget, setClearTarget] = useState<WorkspaceIdentity | null>(null);
  const [actionError, setActionError] = useState<MemoryError | null>(null);
  const [busy, setBusy] = useState(false);

  const workspacePath = workspace?.path;
  const workspaceGeneration = workspace?.generation;

  useEffect(() => {
    let current = true;
    setLoading(true);
    setLoadError(null);
    client.fetchMemory(workspace)
      .then((next) => { if (current) setOverview(next); })
      .catch((cause: unknown) => { if (current) setLoadError(errorCode(cause)); })
      .finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [client, reloadKey, workspacePath, workspaceGeneration]);

  function reload() {
    setReloadKey((value) => value + 1);
  }

  const items = overview?.items ?? [];
  const used = overview?.used_chars ?? 0;
  const limit = overview?.limit_chars ?? 0;
  const skipped = overview?.skipped_count ?? 0;
  const displayedWorkspace = overview?.workspace;
  // A stale list may still be on screen while the next project's read is in flight.
  const listMatchesWorkspace = workspace === undefined
    || (displayedWorkspace !== undefined && sameWorkspace(workspace, displayedWorkspace));
  // Clearing is bound to the project whose list the user confirmed, never the current prop alone.
  const clearReady = clearTarget !== null && displayedWorkspace !== undefined
    && listMatchesWorkspace && sameWorkspace(clearTarget, displayedWorkspace);
  const editingItem = editing && items.some((item) => item.id === editing.item.id) ? editing : null;
  const draftCount = characterCount(draft);
  const draftValid = draftCount >= 1 && draftCount <= MEMORY_CONTENT_LIMIT;
  const editCount = editingItem ? characterCount(editingItem.content) : 0;
  const editValid = editingItem !== null && editCount >= 1 && editCount <= MEMORY_CONTENT_LIMIT;
  const selectedIds = useMemo(() => (
    overview?.items.filter((item) => selected.has(item.id)).map((item) => item.id) ?? []
  ), [overview, selected]);
  const percent = limit > 0
    ? Math.min(100, Math.round((used / limit) * 100))
    : used > 0 ? 100 : 0;
  const meterMax = limit > 0 ? limit : Math.max(used, 1);
  const meterNow = limit > 0 ? Math.min(used, limit) : used;
  // Exactly one state owns the primary style, so no surface can show two primary actions.
  const primary = clearReady && items.length > 0
    ? 'clear'
    : editingItem ? (editValid ? 'save' : null) : draftValid ? 'add' : null;

  useEffect(() => {
    onSelectionChange?.(selectedIds);
  }, [onSelectionChange, selectedIds]);

  useEffect(() => {
    // Switching projects must discard a confirmation the user gave for the previous list.
    setClearTarget(null);
  }, [workspacePath, workspaceGeneration]);

  useEffect(() => {
    // Opening the inline editor replaces the focused button, so move focus into the field.
    if (editing) editRef.current?.focus();
  }, [editing?.item.id]);

  function startEdit(item: MemoryItem) {
    setEditing({ item, content: item.content });
    setEditError(null);
  }

  function cancelEdit() {
    setEditing(null);
    setEditError(null);
  }

  function toggleSelected(itemId: string, checked: boolean) {
    setSelected((current) => {
      const next = new Set(current);
      if (checked) next.add(itemId);
      else next.delete(itemId);
      return next;
    });
  }

  async function addMemory() {
    if (!draftValid || busy) return;
    setBusy(true);
    setAddError(null);
    try {
      await client.addMemory({ content: draft }, workspace);
      setDraft('');
      setDraftTouched(false);
      reload();
    } catch (cause) {
      setAddError(errorCode(cause));
    } finally {
      setBusy(false);
    }
  }

  async function saveEdit() {
    if (!editingItem || !editValid || busy) return;
    const { item, content } = editingItem;
    const patch: PatchMemoryRequest = { content, expected_updated_at: item.updated_at };
    setBusy(true);
    setEditError(null);
    try {
      await client.patchMemory(item.id, patch, workspace);
      setEditing(null);
      reload();
    } catch (cause) {
      const code = errorCode(cause);
      setEditError(code);
      if (code === 'MEMORY_CHANGED') {
        // The token is spent. Leave the editor and show the item as the server now has it.
        setEditing(null);
        reload();
      }
    } finally {
      setBusy(false);
    }
  }

  async function removeItem(itemId: string) {
    if (busy) return;
    setBusy(true);
    setActionError(null);
    try {
      await client.deleteMemory(itemId, workspace);
      if (editing?.item.id === itemId) setEditing(null);
      setSelected((current) => {
        const next = new Set(current);
        next.delete(itemId);
        return next;
      });
      reload();
    } catch (cause) {
      setActionError(errorCode(cause));
    } finally {
      setBusy(false);
    }
  }

  async function removeSelected() {
    if (!selectedIds.length || busy) return;
    const ids = [...selectedIds];
    setBusy(true);
    setActionError(null);
    try {
      await client.deleteMemories(ids, workspace);
      if (editing && ids.includes(editing.item.id)) setEditing(null);
      setSelected(new Set<string>());
      reload();
    } catch (cause) {
      setActionError(errorCode(cause));
    } finally {
      setBusy(false);
    }
  }

  async function clearAll() {
    const target = clearTarget;
    if (!target || !clearReady || busy) return;
    setBusy(true);
    setActionError(null);
    try {
      await client.clearMemory(target);
      setClearTarget(null);
      setSelected(new Set<string>());
      setEditing(null);
      reload();
    } catch (cause) {
      setActionError(errorCode(cause));
    } finally {
      setBusy(false);
    }
  }

  if (!overview && loading) {
    return <p className="assistant-memory__status" role="status">{copy.memoryDrawer.loading}</p>;
  }

  if (!overview && loadError) {
    return (
      <div className="assistant-memory__load-error" role="alert">
        <p>{loadErrorMessage(loadError, copy)}</p>
        <Button variant="default" primary onClick={reload}>{copy.memoryDrawer.retry}</Button>
      </div>
    );
  }

  return (
    <div className="assistant-memory" aria-busy={busy}>
      <section className="assistant-memory__usage" aria-label={copy.receipt.memoryUsage}>
        <div className="assistant-memory__usage-copy">
          <p id={`${id}-usage`} className="assistant-memory__usage-text">
            {fill(copy.memory.usage, { used, limit })}
          </p>
          {limit === 0 && items.length > 0 ? (
            <p className="assistant-memory__skipped">{copy.memory.injectionOff}</p>
          ) : skipped > 0 ? (
            <p className="assistant-memory__skipped">{fill(copy.memory.skipped, { count: skipped })}</p>
          ) : null}
        </div>
        <div
          className="assistant-memory__meter"
          role="progressbar"
          aria-labelledby={`${id}-usage`}
          aria-valuemin={0}
          aria-valuemax={meterMax}
          aria-valuenow={meterNow}
          aria-valuetext={fill(copy.memory.usage, { used, limit })}
        >
          <span className="assistant-memory__meter-fill" style={{ width: `${percent}%` }} />
        </div>
      </section>

      {loading ? <p className="assistant-memory__status" role="status">{copy.memoryDrawer.loading}</p> : null}
      {loadError ? <p className="assistant-memory__error" role="alert">{loadErrorMessage(loadError, copy)}</p> : null}
      {editError ? <p className="assistant-memory__error" role="alert">{errorMessage(editError, copy)}</p> : null}
      {actionError ? <p className="assistant-memory__error" role="alert">{errorMessage(actionError, copy)}</p> : null}

      <section className="assistant-memory__add" aria-label={copy.memory.add}>
        <label className="assistant-memory__field-label" htmlFor={`${id}-memory-content`}>
          {copy.memory.content}
        </label>
        <Textarea
          id={`${id}-memory-content`}
          className="assistant-memory__textarea"
          rows={3}
          value={draft}
          disabled={busy}
          aria-invalid={draftTouched && !draftValid}
          aria-describedby={`${id}-memory-count`}
          onChange={(event) => {
            setDraft(event.currentTarget.value);
            setDraftTouched(true);
            setAddError(null);
          }}
        />
        <div className="assistant-memory__add-actions">
          <span id={`${id}-memory-count`} className="assistant-memory__count">
            {fill(copy.memory.characterCount, { count: draftCount, limit: MEMORY_CONTENT_LIMIT })}
          </span>
          <Button
            variant="default"
            primary={primary === 'add'}
            disabled={!draftValid || busy}
            onClick={() => { void addMemory(); }}
          >
            {copy.memory.add}
          </Button>
        </div>
        {draftTouched && !draftValid ? (
          <p className="assistant-memory__error" role="alert">{copy.memory.invalidContent}</p>
        ) : null}
        {addError ? <p className="assistant-memory__error" role="alert">{errorMessage(addError, copy)}</p> : null}
      </section>

      <div className="assistant-memory__toolbar">
        <Button
          variant="ghost"
          size="sm"
          disabled={selectedIds.length === 0 || busy}
          onClick={() => { void removeSelected(); }}
        >
          {copy.memory.deleteSelected}
        </Button>
        <Button
          variant="destructive"
          size="sm"
          disabled={items.length === 0 || busy || !listMatchesWorkspace}
          onClick={() => {
            if (!overview || !listMatchesWorkspace) return;
            setClearTarget(overview.workspace);
            setActionError(null);
          }}
        >
          {copy.memory.clear}
        </Button>
      </div>

      {clearReady && items.length > 0 ? (
        <div className="assistant-memory__confirm" role="group" aria-label={copy.memory.confirmClear}>
          <p className="assistant-memory__confirm-text">{copy.memory.confirmClear}</p>
          <div className="assistant-memory__row-actions">
            <Button
              variant="destructive"
              primary={primary === 'clear'}
              disabled={busy}
              onClick={() => { void clearAll(); }}
            >
              {copy.confirm}
            </Button>
            <Button variant="ghost" disabled={busy} onClick={() => setClearTarget(null)}>
              {copy.cancel}
            </Button>
          </div>
        </div>
      ) : null}

      {items.length === 0 ? (
        <p className="assistant-memory__empty" role="status">{copy.memory.empty}</p>
      ) : (
        <ul className="assistant-memory__list" aria-label={copy.memoryDrawer.tabs.memory}>
          {items.map((item) => {
            const editingThis = editingItem?.item.id === item.id;
            const editId = `${id}-edit-${item.id}`;
            return (
              <li key={item.id} className="assistant-memory__item" data-memory-id={item.id}>
                {editingThis && editingItem ? (
                  <div className="assistant-memory__editor">
                    <label className="assistant-memory__field-label" htmlFor={editId}>{copy.memory.content}</label>
                    <Textarea
                      ref={editRef}
                      id={editId}
                      className="assistant-memory__textarea"
                      rows={3}
                      value={editingItem.content}
                      disabled={busy}
                      aria-invalid={!editValid}
                      aria-describedby={`${editId}-count`}
                      onChange={(event) => setEditing({ ...editingItem, content: event.currentTarget.value })}
                    />
                    <div className="assistant-memory__add-actions">
                      <span id={`${editId}-count`} className="assistant-memory__count">
                        {fill(copy.memory.characterCount, { count: editCount, limit: MEMORY_CONTENT_LIMIT })}
                      </span>
                      <div className="assistant-memory__row-actions">
                        <Button
                          variant="default"
                          primary={primary === 'save'}
                          disabled={!editValid || busy}
                          onClick={() => { void saveEdit(); }}
                        >
                          {copy.memory.save}
                        </Button>
                        <Button variant="ghost" disabled={busy} onClick={cancelEdit}>{copy.cancel}</Button>
                      </div>
                    </div>
                    {!editValid ? (
                      <p className="assistant-memory__error" role="alert">{copy.memory.invalidContent}</p>
                    ) : null}
                  </div>
                ) : (
                  <>
                    <input
                      type="checkbox"
                      className="assistant-memory__checkbox"
                      aria-label={copy.memory.select}
                      checked={selected.has(item.id)}
                      disabled={busy}
                      onChange={(event) => toggleSelected(item.id, event.currentTarget.checked)}
                    />
                    <MarkdownAuto
                      className="assistant-memory__content"
                      text={item.content}
                      locale={locale}
                    />
                    <div className="assistant-memory__row-actions">
                      <Button variant="ghost" size="sm" disabled={busy} onClick={() => startEdit(item)}>
                        {copy.memory.edit}
                      </Button>
                      <Button
                        variant="destructive"
                        size="sm"
                        disabled={busy}
                        onClick={() => { void removeItem(item.id); }}
                      >
                        {copy.memory.delete}
                      </Button>
                    </div>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
