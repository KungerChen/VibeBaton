import './RfcStep.css';
import { useEffect, useId, useLayoutEffect, useReducer, useRef, useState, type DragEvent } from 'react';
import type {
  BatonApiClient,
  L0ModelOption,
  RfcCheckHint,
  RfcFormatRequest,
  RfcFormatResult,
} from '../../../api/client';
import { useI18n } from '../../../i18n';
import { MESSAGES, type Locale } from '../../../i18n/messages';
import type { BudgetProfile, RfcReadinessResult } from '../../../types/graph';
import { Badge } from '../../ui/badge';
import { Label, Select, Textarea } from '../../ui/input';
import { MarkdownView } from '../../ui/MarkdownView';
import { Modal } from '../../ui/Modal';
import {
  appendMissingSections,
  buildFormatPrompt,
  RFC_TEMPLATE,
  shouldShowDraftActions,
} from './rfcDraftTools';
import {
  createRfcFormatState,
  downloadFilename,
  formatReducer,
  pickDefaultFormatModel,
} from './rfcFormatState';
import { LAUNCH_MESSAGES, translateRfcSection, translateRfcWarning } from './messages';

const CHECK_DELAY_MS = 350;
/** A pasted RFC is a document, not an archive; larger drops are refused. */
export const MAX_DROPPED_RFC_BYTES = 256 * 1024;
const TEXT_FILE = /\.(?:md|markdown|txt)$/i;

type CheckedDraft = { markdown: string; readiness?: RfcReadinessResult | null };

export function useRfcDraft(client: Pick<BatonApiClient, 'checkRfc'>, active: boolean, deferCheck = false) {
  const [markdown, setMarkdown] = useState('');
  const [checked, setChecked] = useState<CheckedDraft>();
  const currentCheck = checked?.markdown === markdown ? checked : undefined;
  // Suspend a queued check while hidden. An issued request can still score the same draft.
  const checking = active && Boolean(markdown.trim()) && currentCheck?.readiness === undefined && (!deferCheck || !!currentCheck);

  useEffect(() => {
    if (!checking) return;
    let current = true;
    const timer = setTimeout(() => {
      setChecked({ markdown });
      void client.checkRfc(markdown).then(
        (readiness) => { if (current) setChecked({ markdown, readiness }); },
        () => { if (current) setChecked({ markdown, readiness: null }); },
      );
    }, CHECK_DELAY_MS);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [checking, client, markdown]);

  function edit(next: string) {
    setMarkdown(next);
    setChecked(undefined);
  }

  return {
    markdown, checking, edit,
    readiness: currentCheck?.readiness,
    checkError: currentCheck?.readiness === null,
  };
}

/** Why a dropped file cannot be read as the RFC text, or null when it can. */
export function droppedFileProblem(file: Pick<File, 'name' | 'type' | 'size'>): 'not_text' | 'too_large' | null {
  if (!file.type.startsWith('text/') && !(file.type === '' && TEXT_FILE.test(file.name))) return 'not_text';
  return file.size > MAX_DROPPED_RFC_BYTES ? 'too_large' : null;
}

type RfcStepProps = {
  rfc: ReturnType<typeof useRfcDraft>;
  /** Receives edits from the paste box, file drops, template and preview actions. */
  onChange(markdown: string): void;
  readOnly?: boolean;
  /** Keep the current preview and undo snapshot while Guided hides this editor. */
  hidden?: boolean;
  onFormatRetentionChange?(retain: boolean): void;
  /** The same editor can stay mounted while the user leaves or switches entry modes. */
  entryMode?: 'chat' | 'paste';
  /** Shown inside the empty box. */
  placeholder?: string;
  /** Workspace verification candidates; null when the hints API is unavailable. */
  hints?: readonly RfcCheckHint[] | null;
  /** Hands the current draft to the chat composer when the caller supports it. */
  onCarryDraft?(draft: string): void;
  /** Options from GET /api/guided/l0-models, in response order. */
  models?: readonly L0ModelOption[];
  /** Selects the default option. Formatting is routine work, so max_quality still prefers standard. */
  budgetProfile?: BudgetProfile;
  /** Identifies the draft's workspace. An omitted ID scopes formatting to this mount. */
  workspaceId?: string | null;
  /** The single read-only formatting call. Formatting stays unavailable until the caller supplies it. */
  formatRfc?(request: RfcFormatRequest, signal?: AbortSignal): Promise<RfcFormatResult>;
  /** Replaces the no-ready-model reason for callers that know why formatting is unavailable. */
  formatDisabledReason?: string;
  /** Overrides the locale from the surrounding interface. */
  locale?: Locale;
};

type ClipboardFallback = { target: 'template' | 'prompt'; text: string };

function appendNote(
  emptyHeadings: readonly string[],
  appended: readonly string[],
  locale: Locale,
  complete: string,
): string | null {
  if (emptyHeadings.length > 0) {
    return locale === 'zh'
      ? `以下已有章节仍为空（${emptyHeadings.join('、')}）。`
      : `Existing sections are still empty (${emptyHeadings.join(', ')}).`;
  }
  return appended.length === 0 ? complete : null;
}

export function RfcStep({
  rfc,
  onChange,
  readOnly = false,
  hidden = false,
  entryMode,
  onFormatRetentionChange,
  placeholder,
  hints = null,
  onCarryDraft,
  models,
  budgetProfile = 'balanced',
  workspaceId = null,
  formatRfc,
  formatDisabledReason,
  locale: localeOverride,
}: RfcStepProps) {
  const { locale: contextLocale } = useI18n();
  const locale = localeOverride ?? contextLocale;
  const { guided, inspector, wizard } = MESSAGES[locale];
  const copy = LAUNCH_MESSAGES[locale];
  const id = useId();
  const [dropping, setDropping] = useState(false);
  const [dropProblem, setDropProblem] = useState<'not_text' | 'too_large' | null>(null);
  const [dropSkipped, setDropSkipped] = useState(false);
  const [templateOpen, setTemplateOpen] = useState(false);
  const [formatOpen, setFormatOpen] = useState(false);
  const [selectedSpec, setSelectedSpec] = useState<string | null>(null);
  const [actionNote, setActionNote] = useState<string | null>(null);
  const [clipboardFallback, setClipboardFallback] = useState<ClipboardFallback | null>(null);
  const [previewMode, setPreviewMode] = useState<'markdown' | 'raw'>('markdown');
  const copyRequest = useRef(0);
  const dropRequest = useRef(0);
  const formatAbort = useRef<AbortController | null>(null);
  const formatWorkspaceId = workspaceId ?? '';
  const [formatState, dispatchFormat] = useReducer(
    formatReducer,
    rfc.markdown,
    (markdown) => createRfcFormatState(formatWorkspaceId, markdown),
  );
  const { readiness } = rfc;
  const draftEmpty = !rfc.markdown.trim();
  const showDraftActions = shouldShowDraftActions({
    checking: rfc.checking,
    checkFailed: rfc.checkError,
    draftEmpty,
    safeForOvernight: readiness?.safe_for_overnight,
  });
  const formatReasonId = `${id}-format-reason`;
  const formatPanelId = `${id}-format-panel`;
  const templateId = `${id}-template`;
  const modelOptions = models ?? [];
  const automatic = pickDefaultFormatModel(modelOptions, budgetProfile).model;
  // A catalog refresh cannot authorize a different provider or effort for this draft.
  const chosen = selectedSpec === null ? automatic : modelOptions.find((option) => option.spec === selectedSpec) ?? null;
  const selectedModel = chosen?.ready === false ? null : chosen;
  const elapsedSeconds = formatState.request.status === 'formatting' ? formatState.request.elapsedSeconds : null;
  const formatting = elapsedSeconds !== null;
  const previewText = formatState.preview?.result.rfc_markdown;
  const canFormat = formatRfc !== undefined && selectedModel !== null && !readOnly;
  const unavailableReason = automatic ? guided.m3.lineup.unavailable : copy.format.noReadyModel;
  const formatReason = canFormat ? null : formatDisabledReason ?? (selectedModel === null ? unavailableReason : null);

  useLayoutEffect(() => {
    dispatchFormat({ type: 'workspaceChanged', newId: formatWorkspaceId });
    setDropProblem(null);
    setDropSkipped(false);
    setFormatOpen(false);
    setSelectedSpec(null);
    return () => {
      formatAbort.current?.abort();
      formatAbort.current = null;
    };
  }, [formatWorkspaceId]);

  useLayoutEffect(() => {
    dispatchFormat({ type: 'editorChanged', text: rfc.markdown });
  }, [formatWorkspaceId, rfc.markdown]);

  useLayoutEffect(() => () => onFormatRetentionChange?.(false), [formatWorkspaceId, onFormatRetentionChange]);
  useLayoutEffect(() => {
    if (formatState.request.status === 'failed' && !formatState.preview) onFormatRetentionChange?.(false);
  }, [formatState.request, formatState.preview, onFormatRetentionChange]);
  useLayoutEffect(() => {
    if (hidden && formatState.needsConfirm) dispatchFormat({ type: 'cancelRestore' });
  }, [hidden, formatState.needsConfirm]);

  // A late clipboard denial must not reveal another draft or a prompt with stale commands.
  const promptHints = JSON.stringify(hints ?? []);
  useLayoutEffect(() => {
    copyRequest.current += 1;
    setClipboardFallback(null);
  }, [formatWorkspaceId, rfc.markdown, locale, promptHints]);

  // A delayed file read belongs only to the editable draft it was dropped on.
  useLayoutEffect(() => () => { dropRequest.current += 1; }, [
    formatWorkspaceId, rfc.markdown, readOnly, entryMode, hidden, formatState.needsConfirm,
  ]);

  useEffect(() => {
    if (!formatting) return;
    const startedAt = performance.now();
    const timer = setInterval(() => {
      const elapsedSeconds = Math.floor((performance.now() - startedAt) / 1000);
      dispatchFormat({ type: 'tick', elapsedSeconds });
    }, 1000);
    return () => clearInterval(timer);
  }, [formatting]);

  async function startFormatting() {
    if (!canFormat || formatting || formatAbort.current) return;
    const originalSnapshot = rfc.markdown;
    const controller = new AbortController();
    formatAbort.current = controller;
    onFormatRetentionChange?.(true);
    dispatchFormat({ type: 'start', workspaceId: formatWorkspaceId, originalSnapshot });
    try {
      const result = await formatRfc({
        markdown: originalSnapshot,
        model_spec: selectedModel.spec,
        locale,
      }, controller.signal);
      if (!controller.signal.aborted) {
        dispatchFormat({ type: 'succeed', workspaceId: formatWorkspaceId, result });
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        dispatchFormat({
          type: 'fail',
          workspaceId: formatWorkspaceId,
          error: error instanceof Error ? error.message : String(error),
        });
      }
    } finally {
      if (formatAbort.current === controller) formatAbort.current = null;
    }
  }

  function applyPreviewEdit(type: 'adopt' | 'restore' | 'confirmRestore') {
    if (readOnly) return;
    const action = { type };
    const next = formatReducer(formatState, action);
    dispatchFormat(action);
    if (next.editorText !== formatState.editorText) editDraft(next.editorText);
  }

  function downloadPreview() {
    if (previewText === undefined) return;
    const url = URL.createObjectURL(new Blob([previewText], { type: 'text/markdown;charset=utf-8' }));
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = downloadFilename(locale);
    document.body.appendChild(anchor);
    try {
      anchor.click();
    } finally {
      anchor.remove();
      setTimeout(() => URL.revokeObjectURL(url), 0);
    }
  }

  function drop(event: DragEvent<HTMLTextAreaElement>) {
    const { files } = event.dataTransfer;
    const file = files[0];
    const skipped = files.length > 1;
    setDropping(false);
    // Dragged text needs nothing: the browser inserts it into the box as plain text.
    if (!file) return;
    event.preventDefault();
    if (readOnly) return;
    const request = ++dropRequest.current;
    const problem = droppedFileProblem(file);
    setDropProblem(problem);
    setDropSkipped(skipped);
    if (!problem) void file.text().then(
      (text) => {
        if (request !== dropRequest.current) return;
        editDraft(text);
        setDropSkipped(skipped);
      },
      () => { if (request === dropRequest.current) setDropProblem('not_text'); },
    );
  }

  function editDraft(next: string) {
    dropRequest.current += 1;
    setDropProblem(null);
    setDropSkipped(false);
    setActionNote(null);
    onChange(next);
  }

  function fillOrAppendTemplate() {
    if (draftEmpty) {
      editDraft(RFC_TEMPLATE[locale]);
      return;
    }
    const { appended, emptyHeadings, text } = appendMissingSections(rfc.markdown, locale);
    if (text !== rfc.markdown) editDraft(text);
    setActionNote(appendNote(emptyHeadings, appended, locale, copy.templateAlreadyComplete));
  }

  async function copyToClipboard(target: ClipboardFallback['target'], text: string) {
    const request = ++copyRequest.current;
    setClipboardFallback(null);
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      if (copyRequest.current === request) setClipboardFallback({ target, text });
    }
  }

  if (hidden) return null;
  return (
    <div className="grid gap-3">
      <div className="rfc-step__field" data-term-skip="true">
        <Label htmlFor={`${id}-markdown`}>{inspector.rfcMarkdownOption}</Label>
        <Textarea
          id={`${id}-markdown`}
          className="rfc-step__markdown"
          value={rfc.markdown}
          spellCheck={false}
          readOnly={readOnly}
          placeholder={placeholder}
          onChange={(event) => editDraft(event.currentTarget.value)}
          data-drag={dropping}
          onDragOver={(event) => {
            if (!event.dataTransfer.types.includes('Files')) return;
            event.preventDefault();
            if (readOnly) event.dataTransfer.dropEffect = 'none';
            setDropping(!readOnly);
          }}
          onDragLeave={() => setDropping(false)}
          onDrop={drop}
        />
      </div>
      {dropProblem && (
        <p className="rfc-step__error" role="alert">
          {dropProblem === 'too_large' ? guided.pasteRfc.dropTooLarge : guided.pasteRfc.dropNotText}
        </p>
      )}
      {dropSkipped && <p className="rfc-step__note" role="status">{guided.pasteRfc.dropSkipped}</p>}
      {showDraftActions && (
        <div className="rfc-step__draft-tools">
          <div className="rfc-step__actions">
            <button
              type="button"
              className="rfc-step__action"
              aria-expanded={formatOpen}
              aria-controls={formatOpen ? formatPanelId : undefined}
              onClick={() => setFormatOpen((open) => !open)}
            >
              {copy.formatWithModel}
            </button>
            <button type="button" className="rfc-step__action" disabled={readOnly} onClick={fillOrAppendTemplate}>
              {draftEmpty ? copy.fillTemplate : copy.appendMissingSections}
            </button>
            <button
              type="button"
              className="rfc-step__action"
              aria-expanded={templateOpen}
              aria-controls={templateOpen ? templateId : undefined}
              onClick={() => setTemplateOpen((open) => !open)}
            >
              {copy.viewTemplate}
            </button>
            <button
              type="button"
              className="rfc-step__action"
              onClick={() => { void copyToClipboard('prompt', buildFormatPrompt({ draft: rfc.markdown, locale, hints })); }}
            >
              {copy.copyFormattingPrompt}
            </button>
            <button
              type="button"
              className="rfc-step__action"
              disabled={readOnly || !onCarryDraft}
              onClick={() => onCarryDraft?.(rfc.markdown)}
            >
              {copy.carryDraftIntoChat}
            </button>
          </div>
          {formatOpen && (
            <div id={formatPanelId} className="rfc-step__format">
              <div className="rfc-step__format-row">
                <Select
                  className="rfc-step__format-select"
                  aria-label={copy.formatWithModel}
                  value={selectedSpec ?? automatic?.spec ?? ''}
                  disabled={formatting || automatic === null || readOnly}
                  onChange={(event) => setSelectedSpec(event.currentTarget.value)}
                >
                  {selectedSpec !== null && !chosen && <option disabled value={selectedSpec}>{selectedSpec}</option>}
                  {modelOptions.map((option) => (
                    <option key={option.spec} value={option.spec} disabled={option.ready === false}>
                      {option.label}
                    </option>
                  ))}
                </Select>
                <button
                  type="button"
                  className="rfc-step__action"
                  disabled={!canFormat || formatting}
                  aria-describedby={formatReason ? formatReasonId : undefined}
                  onClick={() => { void startFormatting(); }}
                >
                  {copy.format.start}
                </button>
              </div>
              {formatReason && <span id={formatReasonId} className="rfc-step__note">{formatReason}</span>}
              {formatState.request.status === 'failed' && (
                <p className="rfc-step__error" role="alert">{copy.format.failed}</p>
              )}
            </div>
          )}
          {actionNote && <p className="rfc-step__note" role="status">{actionNote}</p>}
          {templateOpen && (
            <div id={templateId} className="rfc-step__template" data-term-skip="true">
              <pre className="rfc-step__template-text" tabIndex={0}>{RFC_TEMPLATE[locale]}</pre>
              <button
                type="button"
                className="rfc-step__action"
                onClick={() => { void copyToClipboard('template', RFC_TEMPLATE[locale]); }}
              >
                {copy.copyTemplate}
              </button>
              {clipboardFallback?.target === 'template' && (
                <p className="rfc-step__note" role="status">{copy.clipboardUnavailable}</p>
              )}
            </div>
          )}
          {clipboardFallback?.target === 'prompt' && (
            <div className="rfc-step__fallback" data-term-skip="true">
              <p className="rfc-step__note" role="status">{copy.clipboardUnavailable}</p>
              <textarea
                className="rfc-step__fallback-text"
                readOnly
                rows={8}
                value={clipboardFallback.text}
                aria-label={copy.clipboardUnavailable}
                onFocus={(event) => event.currentTarget.select()}
              />
            </div>
          )}
        </div>
      )}
      {elapsedSeconds !== null && (
        <p className="rfc-step__format-elapsed tabular-nums" role="status">
          {copy.format.elapsedSeconds(elapsedSeconds)}
        </p>
      )}
      {previewText !== undefined && (
        <div className="rfc-step__preview">
          <div className="markdown-document__head">
            <div
              className="markdown-document__modes"
              role="group"
              aria-label={guided.dock.viewModeAria}
            >
              <button
                type="button"
                className="markdown-document__mode"
                aria-pressed={previewMode === 'markdown'}
                onClick={() => setPreviewMode('markdown')}
              >
                {guided.dock.viewMarkdown}
              </button>
              <button
                type="button"
                className="markdown-document__mode"
                aria-pressed={previewMode === 'raw'}
                onClick={() => setPreviewMode('raw')}
              >
                {guided.dock.viewRaw}
              </button>
            </div>
          </div>
          {previewMode === 'markdown' ? (
            <div
              className="rfc-step__preview-rendered"
              data-markdown="block"
              tabIndex={0}
              role="region"
              aria-label={guided.pasteRfc.previewTitle}
            >
              <MarkdownView markdown={previewText} locale={locale} />
            </div>
          ) : (
            <pre
              className="rfc-step__preview-text"
              tabIndex={0}
              role="region"
              aria-label={guided.pasteRfc.previewTitle}
            >
              {previewText}
            </pre>
          )}
          <div className="rfc-step__actions">
            <button
              type="button"
              className="rfc-step__action"
              disabled={readOnly || previewText === rfc.markdown}
              onClick={() => applyPreviewEdit('adopt')}
            >
              {copy.format.adopt}
            </button>
            <button type="button" className="rfc-step__action" onClick={downloadPreview}>
              {copy.format.downloadMd}
            </button>
            <button
              type="button"
              className="rfc-step__action"
              disabled={readOnly || !formatState.adoption}
              onClick={() => applyPreviewEdit('restore')}
            >
              {copy.format.restoreOriginal}
            </button>
          </div>
        </div>
      )}
      <div className="grid gap-2 empty:hidden" aria-live="polite">
        {rfc.checking && <p className="rfc-step__note">{copy.checkingRfc}</p>}
        {rfc.checkError && <p className="rfc-step__error">{copy.checkError}</p>}
        {readiness && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="secondary" className="rfc-step__readiness-score">
                {wizard.readinessScore(readiness.score)}
              </Badge>
              <Badge variant="outline">
                {readiness.safe_for_overnight ? copy.safeForOvernight : copy.unsafeForOvernight}
              </Badge>
            </div>
            <RfcWarnings readiness={readiness} locale={locale} />
          </>
        )}
      </div>
      {formatState.needsConfirm && (
        <Modal open title={copy.format.confirmRestoreTitle} onClose={() => dispatchFormat({ type: 'cancelRestore' })}>
          <div className="rfc-step__confirm">
            <p className="rfc-step__note">{copy.format.confirmRestoreBody}</p>
            <div className="rfc-step__actions rfc-step__confirm-actions">
              <button
                type="button"
                className="rfc-step__action"
                onClick={() => dispatchFormat({ type: 'cancelRestore' })}
              >
                {inspector.cancel}
              </button>
              <button
                type="button"
                className="rfc-step__action"
                disabled={readOnly}
                onClick={() => applyPreviewEdit('confirmRestore')}
              >
                {copy.format.restoreOriginal}
              </button>
            </div>
          </div>
        </Modal>
      )}
    </div>
  );
}

function RfcWarnings({ readiness, locale }: { readiness: RfcReadinessResult; locale: Locale }) {
  const { wizard } = MESSAGES[locale];
  const warnings = readiness.warnings.map((warning) => translateRfcWarning(warning, wizard.warnings));
  if (readiness.missing_sections.length > 0) {
    const sections = readiness.missing_sections.map((section) => translateRfcSection(section, locale, wizard));
    warnings.unshift(`${wizard.warnings.missingSections} · ${sections.join(locale === 'zh' ? '、' : ', ')}`);
  }
  if (readiness.detected_commands.length === 0) warnings.push(wizard.warnings.missingVerificationCommand);
  if (warnings.length === 0) return null;

  return (
    <div className="text-xs text-muted-foreground">
      <p className="mb-1 mt-0 text-lg font-semibold text-text-strong">{wizard.warnings.title}</p>
      <ul className="rfc-step__warnings">
        {warnings.map((warning) => <li key={warning}>{warning}</li>)}
      </ul>
    </div>
  );
}
