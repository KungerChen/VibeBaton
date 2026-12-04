import './RfcStep.css';
import { useEffect, useId, useRef, useState, type DragEvent } from 'react';
import type { BatonApiClient, RfcCheckHint } from '../../../api/client';
import { useI18n } from '../../../i18n';
import { MESSAGES, type Locale } from '../../../i18n/messages';
import type { RfcReadinessResult } from '../../../types/graph';
import { Badge } from '../../ui/badge';
import { Label, Textarea } from '../../ui/input';
import {
  appendMissingSections,
  buildFormatPrompt,
  RFC_TEMPLATE,
  shouldShowDraftActions,
} from './rfcDraftTools';
import { LAUNCH_MESSAGES, translateRfcSection, translateRfcWarning } from './messages';

const CHECK_DELAY_MS = 350;
/** A pasted RFC is a document, not an archive; larger drops are refused. */
export const MAX_DROPPED_RFC_BYTES = 256 * 1024;
const TEXT_FILE = /\.(?:md|markdown|txt)$/i;

type CheckedDraft = { markdown: string; readiness: RfcReadinessResult | null };

export function useRfcDraft(client: Pick<BatonApiClient, 'checkRfc'>, active: boolean) {
  const [markdown, setMarkdown] = useState('');
  const [checked, setChecked] = useState<CheckedDraft>();
  const currentCheck = checked?.markdown === markdown ? checked : undefined;
  const checking = active && Boolean(markdown.trim()) && !currentCheck;

  useEffect(() => {
    if (!checking) return;
    let current = true;
    const timer = setTimeout(() => {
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
  /** Receives edits from the paste box, file drops, and template actions. */
  onChange(markdown: string): void;
  readOnly?: boolean;
  /** Shown inside the empty box. */
  placeholder?: string;
  /** Workspace verification candidates; null when the hints API is unavailable. */
  hints?: readonly RfcCheckHint[] | null;
  /** Hands the current draft to the chat composer when the caller supports it. */
  onCarryDraft?(draft: string): void;
  /** Shown with the disabled format action until model formatting lands in M2. */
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
  placeholder,
  hints = null,
  onCarryDraft,
  formatDisabledReason,
  locale: localeOverride,
}: RfcStepProps) {
  const { locale: contextLocale } = useI18n();
  const locale = localeOverride ?? contextLocale;
  const { guided, inspector, wizard } = MESSAGES[locale];
  const copy = LAUNCH_MESSAGES[locale];
  const id = useId();
  const [dropProblem, setDropProblem] = useState<'not_text' | 'too_large' | null>(null);
  const [templateOpen, setTemplateOpen] = useState(false);
  const [actionNote, setActionNote] = useState<string | null>(null);
  const [clipboardFallback, setClipboardFallback] = useState<ClipboardFallback | null>(null);
  const copyRequest = useRef(0);
  const { readiness } = rfc;
  const draftEmpty = !rfc.markdown.trim();
  const showDraftActions = shouldShowDraftActions({
    checking: rfc.checking,
    checkFailed: rfc.checkError,
    draftEmpty,
    safeForOvernight: readiness?.safe_for_overnight,
  });
  const formatReasonId = `${id}-format-reason`;
  const templateId = `${id}-template`;
  const formatReason = formatDisabledReason ?? (locale === 'zh'
    ? '模型整理功能暂不可用。'
    : 'Model formatting is currently unavailable.');

  function drop(event: DragEvent<HTMLTextAreaElement>) {
    const file = event.dataTransfer.files[0];
    // Dragged text needs nothing: the browser inserts it into the box as plain text.
    if (!file || readOnly) return;
    event.preventDefault();
    const problem = droppedFileProblem(file);
    setDropProblem(problem);
    if (!problem) void file.text().then(editDraft, () => setDropProblem('not_text'));
  }

  function editDraft(next: string) {
    setDropProblem(null);
    setActionNote(null);
    copyRequest.current += 1;
    setClipboardFallback(null);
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
          onDragOver={(event) => { if (event.dataTransfer.types.includes('Files')) event.preventDefault(); }}
          onDrop={drop}
        />
      </div>
      {dropProblem && (
        <p className="rfc-step__error" role="alert">
          {dropProblem === 'too_large' ? guided.pasteRfc.dropTooLarge : guided.pasteRfc.dropNotText}
        </p>
      )}
      {showDraftActions && (
        <div className="rfc-step__draft-tools">
          <div className="rfc-step__actions">
            <button
              type="button"
              className="rfc-step__action"
              disabled
              title={formatReason}
              aria-describedby={formatReasonId}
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
          <span id={formatReasonId} className="sr-only">{formatReason}</span>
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
      <div className="grid gap-2 empty:hidden" aria-live="polite">
        {rfc.checking && <p className="rfc-step__note">{copy.checkingRfc}</p>}
        {rfc.checkError && <p className="rfc-step__error">{copy.checkError}</p>}
        {readiness && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="secondary">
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
