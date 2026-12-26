import { useId, useState } from 'react';
import { ApiError } from '../../api/client';
import { useI18n } from '../../i18n';
import type { Locale } from '../../i18n/messages';
import type { WorkspaceIdentity } from '../../lib/workspaceEvents';
import { Button } from '../ui/button';
import { Label, Select } from '../ui/input';
import { Switch } from '../ui/switch';
import { assistantApi, type AssistantApiClient } from './api';
import { ASSISTANT_STRINGS } from './strings';
import type { AssistantExportRequest } from './types';
import './ExportBar.css';

export interface ExportBarProps {
  client?: Pick<AssistantApiClient, 'exportAssistantData'>;
  locale?: Locale;
  selectedMemoryIds?: readonly string[];
  selectedSessionIds?: readonly string[];
  expectedWorkspace?: WorkspaceIdentity;
  primary?: boolean;
}

type ExportScope = AssistantExportRequest['scope'];
type ExportFormat = AssistantExportRequest['format'];

function downloadError(cause: unknown, locale: Locale): string {
  const copy = ASSISTANT_STRINGS[locale];
  if (!(cause instanceof ApiError)) return copy.requestFailed;
  if (cause.status === 413 || cause.code === 'EXPORT_TOO_LARGE') return copy.errors.EXPORT_TOO_LARGE;
  if (cause.status === 400 && cause.code === 'EMPTY_SELECTION') return copy.errors.EMPTY_SELECTION;
  if (cause.code === 'WORKSPACE_CHANGED') return copy.errors.WORKSPACE_CHANGED;
  return copy.requestFailed;
}

export function ExportBar({
  client = assistantApi,
  locale: localeOverride,
  selectedMemoryIds = [],
  selectedSessionIds = [],
  expectedWorkspace,
  primary,
}: ExportBarProps) {
  const { locale } = useI18n();
  const language = localeOverride ?? locale;
  const copy = ASSISTANT_STRINGS[language].export;
  const id = useId();
  const [scope, setScope] = useState<ExportScope>('all');
  const [format, setFormat] = useState<ExportFormat>('markdown');
  const [redacted, setRedacted] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const emptySelection = scope === 'selected'
    && selectedMemoryIds.length === 0 && selectedSessionIds.length === 0;

  async function download() {
    if (busy || emptySelection) return;
    const request: AssistantExportRequest = {
      scope,
      format,
      redacted,
      ...(scope === 'selected'
        ? { memory_ids: [...selectedMemoryIds], session_ids: [...selectedSessionIds] }
        : {}),
    };
    setBusy(true);
    setError(null);
    try {
      const { filename, content } = await client.exportAssistantData(request, expectedWorkspace);
      const type = format === 'json' ? 'application/json' : 'text/markdown;charset=utf-8';
      const url = URL.createObjectURL(new Blob([content], { type }));
      const anchor = document.createElement('a');
      anchor.href = url;
      anchor.download = filename;
      document.body.appendChild(anchor);
      try {
        anchor.click();
      } finally {
        anchor.remove();
        setTimeout(() => URL.revokeObjectURL(url), 0);
      }
    } catch (cause) {
      setError(downloadError(cause, language));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="assistant-export-bar" aria-labelledby={`${id}-title`}>
      <h3 className="assistant-export-bar__title" id={`${id}-title`}>{copy.title}</h3>
      <div className="assistant-export-bar__controls">
        <div className="assistant-export-bar__field">
          <Label htmlFor={`${id}-scope`}>{copy.scope}</Label>
          <Select
            id={`${id}-scope`}
            value={scope}
            onChange={(event) => setScope(event.currentTarget.value as ExportScope)}
          >
            <option value="all">{copy.all}</option>
            <option value="selected">{copy.selected}</option>
          </Select>
        </div>
        <div className="assistant-export-bar__field">
          <Label htmlFor={`${id}-format`}>{copy.format}</Label>
          <Select
            id={`${id}-format`}
            value={format}
            onChange={(event) => setFormat(event.currentTarget.value as ExportFormat)}
          >
            <option value="markdown">{copy.formats.markdown}</option>
            <option value="json">{copy.formats.json}</option>
          </Select>
        </div>
        <div className="assistant-export-bar__field assistant-export-bar__redacted">
          <Label id={`${id}-redacted-label`} htmlFor={`${id}-redacted`}>{copy.redacted}</Label>
          <Switch
            id={`${id}-redacted`}
            checked={redacted}
            aria-labelledby={`${id}-redacted-label`}
            aria-describedby={`${id}-redacted-hint`}
            onCheckedChange={setRedacted}
          />
        </div>
      </div>
      <p className="assistant-export-bar__hint" id={`${id}-redacted-hint`}>{copy.redactedHint}</p>
      {emptySelection ? (
        <p className="assistant-export-bar__hint" role="status">
          {ASSISTANT_STRINGS[language].errors.EMPTY_SELECTION}
        </p>
      ) : scope === 'selected' ? (
        <p className="assistant-export-bar__hint" role="status">
          {copy.selectedCount
            .replace('{memories}', String(selectedMemoryIds.length))
            .replace('{sessions}', String(selectedSessionIds.length))}
        </p>
      ) : null}
      {error !== null && <p className="assistant-export-bar__error" role="alert">{error}</p>}
      <Button
        className="assistant-export-bar__download"
        variant="default"
        primary={primary}
        disabled={busy || emptySelection}
        onClick={download}
      >
        {busy ? copy.preparing : copy.download}
      </Button>
    </section>
  );
}
