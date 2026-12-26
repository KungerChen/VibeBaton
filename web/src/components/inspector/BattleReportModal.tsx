import { Check } from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { BatonApiClient } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { Button } from '../ui/button';
import { MarkdownView } from '../ui/MarkdownView';
import { Modal } from '../ui/Modal';

export interface BattleReport {
  runId: string;
  lang: Locale;
  markdown: string;
}

type ReportToast = (message: string, kind?: 'ok' | 'err') => void;

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** Reads a run's battle report on request and again when the language changes while it is open. */
export function useBattleReport(
  client: Pick<BatonApiClient, 'getRunReport'>,
  locale: Locale,
  onToast: ReportToast,
  visible = true,
) {
  const [report, setReport] = useState<BattleReport | null>(null);
  const [loading, setLoading] = useState(false);
  const request = useRef(0);
  useEffect(() => () => { request.current++; }, []);

  const load = useCallback(async (id: number, runId: string) => {
    setLoading(true);
    try {
      const markdown = await client.getRunReport(runId, locale);
      if (id === request.current) setReport({ runId, lang: locale, markdown });
    } catch (error) {
      if (id === request.current) onToast(errorText(error), 'err');
    } finally {
      if (id === request.current) setLoading(false);
    }
  }, [client, locale, onToast]);

  useEffect(() => {
    if (!visible || !report || report.lang === locale) return;
    const id = ++request.current;
    void load(id, report.runId);
    return () => {
      if (id !== request.current) return;
      request.current++;
      setLoading(false);
    };
  }, [load, locale, report, visible]);

  async function show(runId: string) {
    if (!loading) await load(++request.current, runId);
  }

  function close() {
    request.current++;
    setReport(null);
    setLoading(false);
  }

  return { report, loading, show, close };
}

/** The battle report of one run, rendered or as raw Markdown, with a copy button; Pro and the workbench share it. */
export function BattleReportModal({ report, locale, onClose, onToast }: {
  report: BattleReport;
  locale: Locale;
  onClose(): void;
  onToast: ReportToast;
}) {
  const messages = MESSAGES[locale];
  const [rawMode, setRawMode] = useState(false);
  const [copied, setCopied] = useState(false);
  const copyTimer = useRef<number | undefined>(undefined);
  const copyRequest = useRef(0);

  useEffect(() => {
    setCopied(false);
    return () => {
      copyRequest.current++;
      if (copyTimer.current !== undefined && typeof window !== 'undefined') {
        window.clearTimeout(copyTimer.current);
      }
    };
  }, [locale, report]);

  async function copyMarkdown() {
    const id = ++copyRequest.current;
    try {
      await navigator.clipboard.writeText(report.markdown);
    } catch {
      if (id !== copyRequest.current) return;
      setCopied(false);
      setRawMode(true);
      onToast(messages.guided.pasteRfc.draftActions.clipboardUnavailable, 'err');
      return;
    }
    if (id !== copyRequest.current) return;
    setCopied(true);
    if (typeof window !== 'undefined') {
      window.clearTimeout(copyTimer.current);
      copyTimer.current = window.setTimeout(() => setCopied(false), 2000);
    }
    onToast(messages.toasts.reportCopied, 'ok');
  }

  return (
    <Modal open wide title={messages.inspector.modalReportTitle} onClose={onClose}>
      <div className="right-inspector__report-toolbar">
        <code className="text-xs font-mono text-muted-foreground">{report.runId}</code>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant={!rawMode ? 'selected' : 'outline'}
            size="sm"
            aria-pressed={!rawMode}
            onClick={() => setRawMode(false)}
          >
            {messages.inspector.reportRendered}
          </Button>
          <Button
            variant={rawMode ? 'selected' : 'outline'}
            size="sm"
            aria-pressed={rawMode}
            onClick={() => setRawMode(true)}
          >
            {messages.inspector.reportRaw}
          </Button>
          <Button variant="secondary" size="sm" aria-live="polite" onClick={() => void copyMarkdown()}>
            {copied ? (
              <>
                <Check size={14} aria-hidden="true" />
                <span>{messages.inspector.copiedInline}</span>
              </>
            ) : messages.inspector.reportCopy}
          </Button>
        </div>
      </div>
      {rawMode ? (
        <pre className="right-inspector__report">{report.markdown}</pre>
      ) : (
        <div className="right-inspector__report-body">
          <MarkdownView markdown={report.markdown} />
        </div>
      )}
    </Modal>
  );
}
