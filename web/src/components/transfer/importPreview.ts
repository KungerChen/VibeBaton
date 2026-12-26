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

type GraphCopy = (typeof MESSAGES)[Locale]['transfer']['importModal']['errors']['graph'];
/** The validator's English error shapes, most specific first; each maps to the same message in the reader's language. */
const GRAPH_ERRORS: ReadonlyArray<readonly [RegExp, (copy: GraphCopy, m: RegExpExecArray) => string]> = [
  [/^Unknown node type '(.*)' at (.+)\.type$/, (c, m) => c.unknownNodeType(m[1], m[2])],
  [/^(.+) is missing required field '(.*)'$/, (c, m) => c.missingField(m[1], m[2])],
  [/^(.+)\.position must have finite numeric x and y$/, (c, m) => c.badPosition(m[1])],
  [/^(.+)\.max_loops must be an integer$/, (c, m) => c.maxLoopsNotInteger(m[1])],
  [/^(.+)\.([^.\s]+) must have type (.+)$/, (c, m) => c.wrongType(m[1], m[2], m[3])],
  [/^(.+) handles must be strings$/, (c, m) => c.handlesNotStrings(m[1])],
  [/^(.+) must be a JSON object$/, (c, m) => c.notObject(m[1])],
  [/^Workflow graph must contain at least one node$/, (c) => c.noNodes],
  [/^Duplicate node id '(.*)'$/, (c, m) => c.duplicateNode(m[1])],
  [/^Duplicate edge id '(.*)'$/, (c, m) => c.duplicateEdge(m[1])],
  [/^Edge '(.*)' has dangling source '(.*)'$/, (c, m) => c.danglingSource(m[1], m[2])],
  [/^Edge '(.*)' has dangling target '(.*)'$/, (c, m) => c.danglingTarget(m[1], m[2])],
  [/^Workflow graph has no entry nodes$/, (c) => c.noEntry],
  [/^Unbounded cycle without max_loops >= 1: (.*)$/, (c, m) => c.unboundedCycle(m[1])],
];

/** Errors that are not the validator's (already localized, or from elsewhere) pass through unchanged. */
export function localizeGraphError(error: string, locale: Locale): string {
  const copy = MESSAGES[locale].transfer.importModal.errors.graph;
  for (const [pattern, render] of GRAPH_ERRORS) {
    const match = pattern.exec(error);
    if (match) return render(copy, match);
  }
  return error;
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
      validationErrors: (result?.errors ?? []).map((error) => localizeGraphError(error, locale)),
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
