import { Check } from 'lucide-react';
import { useEffect, useEffectEvent, useRef, useState } from 'react';
import type { BatonApiClient } from '../../api/client';
import { MESSAGES, type Locale } from '../../i18n/messages';
import { useTextCopy } from '../../lib/useTextCopy';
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
  const pending = useRef<{ runId: string } | null>(null);
  useEffect(() => () => { pending.current = null; }, []);

  async function load(runId: string) {
    const request = { runId };
    pending.current = request;
    setLoading(true);
    try {
      const markdown = await client.getRunReport(runId, locale);
      if (pending.current === request) setReport({ runId, lang: locale, markdown });
    } catch (error) {
      if (pending.current === request) {
        setReport(null);
        onToast(errorText(error), 'err');
      }
    } finally {
      if (pending.current === request) {
        pending.current = null;
        setLoading(false);
      }
    }
  }

  const refresh = useEffectEvent(() => {
    const runId = pending.current?.runId ?? report?.runId;
    if (visible && runId && report?.lang !== locale) void load(runId);
    else if (pending.current) {
      pending.current = null;
      setLoading(false);
    }
  });
  useEffect(() => { refresh(); }, [locale, visible]);

  async function show(runId: string) {
    if (visible && !pending.current) await load(runId);
  }

  function close() {
    pending.current = null;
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
  const current = report.lang === locale;
  const copy = useTextCopy(current ? report.markdown : null, report, 2000);
  if (!current) return (
    <Modal open wide title={messages.inspector.modalReportTitle} onClose={onClose}>
      <p role="status">{messages.guided.signOff.battleReportLoading}</p>
    </Modal>
  );

  async function copyMarkdown() {
    const result = await copy.write();
    if (result === 'copied') onToast(messages.toasts.reportCopied, 'ok');
    if (result === 'failed') {
      setRawMode(true);
      onToast(messages.guided.pasteRfc.draftActions.clipboardUnavailable, 'err');
    }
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
            {copy.status === 'copied' ? (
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
