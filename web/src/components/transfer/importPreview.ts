import type { detectTransferInput } from '../../engine/caseReplay';
import { formatDurationSec } from '../../engine/liveClock';
import { validateGraph } from '../../engine/localSimulator';
import { MESSAGES, type Locale } from '../../i18n/messages';

export interface ImportPreview {
  typeBadge: 'recipe' | 'case';
  name: string;
  nodeCount: number;
  edgeCount: number;
  validationOk: boolean;
  validationErrors: string[];
  redactionClean?: boolean;
  durationLabel?: string;
  taskSummary?: string;
  warnings: string[];
  overwriteWarningKey?: 'transfer.importModal.overwriteWarning';
}

// validateGraph mirrors the server validator and reports in English; its only warning is localized here.
function localizeGraphWarning(warning: string, locale: Locale): string {
  const unreachable = /^Unreachable node '(.*)'$/.exec(warning);
  return unreachable ? MESSAGES[locale].transfer.importModal.errors.unreachableNode(unreachable[1]) : warning;
}

export function buildImportPreview(
  result: ReturnType<typeof detectTransferInput> | null,
  locale: Locale,
  canvasDirty = false,
): ImportPreview {
  const overwriteWarning = canvasDirty
    ? { overwriteWarningKey: 'transfer.importModal.overwriteWarning' as const }
    : {};
  if (!result || result.kind === 'invalid') {
    return {
      // Keep the default action label while detection is unsuccessful.
      typeBadge: 'recipe',
      name: '',
      nodeCount: 0,
      edgeCount: 0,
      validationOk: false,
      validationErrors: result?.errors ?? [],
      warnings: [],
      ...overwriteWarning,
    };
  }

  const graph = result.kind === 'case' ? result.bundle.graph : result.graph;
  const preview: ImportPreview = {
    typeBadge: result.kind,
    name: graph.name || graph.id,
    nodeCount: graph.nodes.length,
    edgeCount: graph.edges.length,
    validationOk: true,
    validationErrors: [],
    warnings: validateGraph(graph).warnings.map((warning) => localizeGraphWarning(warning, locale)),
    ...overwriteWarning,
  };
  if (result.kind === 'recipe') return preview;

  const { title, meta, redaction_report } = result.bundle;
  return {
    ...preview,
    name: title || preview.name,
    redactionClean: redaction_report.clean,
    durationLabel: formatDurationSec(meta.elapsed_sec, locale),
    taskSummary: `${meta.tasks_passed}/${meta.tasks_total}`,
  };
}
