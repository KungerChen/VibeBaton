import {
  Check,
  CircleAlert,
  Info,
  Lightbulb,
  OctagonAlert,
  TriangleAlert,
} from 'lucide-react';
import { Fragment, lazy, memo, Suspense, type ReactNode } from 'react';
import type { Locale } from '../../../i18n/messages';
import { ASSISTANT_STRINGS } from '../../assistant/strings';
import { TermScope } from '../../term/TermScope';
import { highlightCode } from './highlight';
import { getTableMetadata, tokenizeInlineMarkdown } from './parser';
import type { AlertKind, LinkDefinition, MarkdownBlock } from './types';

const TypesetMath = lazy(() => import('./math'));

function MathFormula({ tex, displayMode, pending }: { tex: string; displayMode: boolean; pending?: boolean }) {
  const source = displayMode
    ? <pre className="markdown-view__math-pending"><code>{tex}</code></pre>
    : <code className="markdown-view__math-pending">{tex}</code>;
  if (pending) return source;
  return <Suspense fallback={source}><TypesetMath tex={tex} displayMode={displayMode} /></Suspense>;
}

const MAX_INLINE_DEPTH = 6;
const CJK_BOUNDARY_RE = /[\u4E00-\u9FFF\u3400-\u4DBF\u3040-\u30FF\uAC00-\uD7AF]/;
const COMMAND_LANG_RE = /^(?:sh|bash|zsh|powershell|pwsh|cmd)$/i;

export interface RenderInlineOptions {
  breaks?: boolean;
  definitions?: ReadonlyMap<string, LinkDefinition>;
  disableLinks?: boolean;
  allowLinks?: boolean;
  termLocale?: Locale;
  allowBr?: boolean;
  depth?: number;
}

function normalizeTextLineBreaks(value: string, breaks: boolean): ReactNode {
  if (!value.includes('\n')) return value;
  if (breaks) {
    const parts = value.split('\n');
    return parts.map((part, idx) => (
      <Fragment key={idx}>
        {idx > 0 ? <br /> : null}
        {part}
      </Fragment>
    ));
  }
  let out = '';
  for (let i = 0; i < value.length; i += 1) {
    if (value[i] === '\n') {
      const prev = value[i - 1];
      const next = value[i + 1];
      if (prev && next && CJK_BOUNDARY_RE.test(prev) && CJK_BOUNDARY_RE.test(next)) {
        continue;
      }
      out += ' ';
    } else {
      out += value[i];
    }
  }
  return out;
}

function renderTextLeaf(value: string, options: RenderInlineOptions): ReactNode {
  if (!value) return value;
  const breaks = options.breaks ?? false;
  if (options.termLocale && !options.disableLinks) {
    if (breaks && value.includes('\n')) {
      return value.split('\n').map((part, idx) => (
        <Fragment key={idx}>
          {idx > 0 ? <br /> : null}
          {part ? <TermScope text={part} locale={options.termLocale} /> : null}
        </Fragment>
      ));
    }
    const normalized = normalizeTextLineBreaks(value, false);
    return typeof normalized === 'string'
      ? <TermScope text={normalized} locale={options.termLocale} />
      : normalized;
  }
  return normalizeTextLineBreaks(value, breaks);
}

export function renderInlineContent(text: string, options: RenderInlineOptions = {}): ReactNode {
  const depth = options.depth ?? 0;
  if (depth >= MAX_INLINE_DEPTH) {
    return renderTextLeaf(text, options);
  }
  const tokens = tokenizeInlineMarkdown(text, {
    definitions: options.definitions,
    allowBr: options.allowBr ?? true,
    allowLinks: options.allowLinks ?? true,
  });

  if (tokens.length === 1 && tokens[0].kind === 'text') {
    return renderTextLeaf(tokens[0].value, options);
  }

  const childOpts: RenderInlineOptions = { ...options, depth: depth + 1 };

  return tokens.map((token, idx) => {
    switch (token.kind) {
      case 'text':
        return <Fragment key={idx}>{renderTextLeaf(token.value, options)}</Fragment>;
      case 'code':
        return <code key={idx}>{token.value}</code>;
      case 'br':
        return <br key={idx} />;
      case 'math':
        return <MathFormula key={idx} tex={token.value} displayMode={false} />;
      case 'bold':
        return <strong key={idx}>{renderInlineContent(token.value, childOpts)}</strong>;
      case 'italic':
        return <em key={idx}>{renderInlineContent(token.value, childOpts)}</em>;
      case 'strike':
        return <del key={idx}>{renderInlineContent(token.value, childOpts)}</del>;
      case 'link': {
        const inner = token.label === token.href
          ? token.label
          : renderInlineContent(token.label, { ...childOpts, allowLinks: false });
        if (options.disableLinks) {
          return <Fragment key={idx}>{inner}</Fragment>;
        }
        return (
          <a
            key={idx}
            href={token.href}
            title={token.title}
            target="_blank"
            rel="noreferrer"
          >
            {inner}
          </a>
        );
      }
    }
  });
}

function renderAlertIcon(alert: AlertKind): ReactNode {
  const props = { size: 15, className: 'markdown-view__alert-icon', 'aria-hidden': true as const };
  switch (alert) {
    case 'note':
      return <Info {...props} />;
    case 'tip':
      return <Lightbulb {...props} />;
    case 'important':
      return <CircleAlert {...props} />;
    case 'warning':
      return <TriangleAlert {...props} />;
    case 'caution':
      return <OctagonAlert {...props} />;
  }
}

export interface BlockRenderContext {
  locale: Locale;
  breaks: boolean;
  disableLinks: boolean;
  showCopyButton: boolean;
  termLocale?: Locale;
  definitions: ReadonlyMap<string, LinkDefinition>;
  copyStyle: 'text' | 'icon';
  copyFeedback: { path: string; code: string; ok: boolean } | null;
  onCopy: (path: string, code: string) => void;
  streaming: boolean;
}

const RenderBlock = memo(function RenderBlock({
  block,
  path,
  ctx,
}: {
  block: MarkdownBlock;
  path: string;
  ctx: BlockRenderContext;
}) {
  const labels = ASSISTANT_STRINGS[ctx.locale];
  const inlineOpts: RenderInlineOptions = {
    breaks: ctx.breaks,
    definitions: ctx.definitions,
    disableLinks: ctx.disableLinks,
    termLocale: ctx.termLocale,
  };

  switch (block.kind) {
    case 'heading': {
      const Tag = `h${block.level}` as const;
      return <Tag>{renderInlineContent(block.text, inlineOpts)}</Tag>;
    }
    case 'paragraph':
      return <p>{renderInlineContent(block.text, inlineOpts)}</p>;
    case 'hr':
      return <hr />;
    case 'math':
      return <MathFormula tex={block.tex} displayMode pending={block.open === true} />;
    case 'code': {
      const canCopy = ctx.showCopyButton && !ctx.disableLinks;
      const hasLanguage = block.language !== '';
      const feedback = ctx.copyFeedback?.path === path && ctx.copyFeedback.code === block.code ? ctx.copyFeedback : null;
      const iconOnly = ctx.copyStyle === 'icon';
      const isCommand = COMMAND_LANG_RE.test(block.language);
      const copyLabel = feedback ? (feedback.ok ? labels.copied
        : ctx.locale === 'zh' ? '复制失败，请手动复制' : 'Copy failed. Select and copy the code.')
        : iconOnly && isCommand && ctx.locale === 'zh' ? '复制命令' : labels.copyCode;
      return (
        <div className="markdown-view__code" data-copy-style={iconOnly ? 'icon' : undefined}>
          {(hasLanguage || canCopy) && (
            <div className="markdown-view__code-head">
              {hasLanguage ? (
                <span className="markdown-view__code-tag">{block.language}</span>
              ) : (
                <span className="markdown-view__code-spacer" aria-hidden="true" />
              )}
              {canCopy ? (
                <button
                  type="button"
                  className="markdown-view__copy"
                  data-copied={feedback?.ok ? 'true' : undefined}
                  data-copy-failed={feedback?.ok === false ? 'true' : undefined}
                  aria-label={copyLabel}
                  title={copyLabel}
                  onClick={() => ctx.onCopy(path, block.code)}
                >
                  {iconOnly ? (
                    feedback ? <span aria-hidden="true">{feedback.ok ? '✓' : '!'}</span> : (
                      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                        <rect x="5.5" y="5.5" width="7.5" height="7.5" rx="1.2" stroke="currentColor" strokeWidth="1.3" />
                        <path d="M10.5 5.5V4.2A1.2 1.2 0 0 0 9.3 3H4.2A1.2 1.2 0 0 0 3 4.2v5.1a1.2 1.2 0 0 0 1.2 1.2h1.3" stroke="currentColor" strokeWidth="1.3" />
                      </svg>
                    )
                  ) : copyLabel}
                </button>
              ) : null}
            </div>
          )}
          <pre data-command={isCommand || undefined}>
            <code>{highlightCode(block.code, block.language, ctx.streaming && block.open)}</code>
          </pre>
        </div>
      );
    }
    case 'blockquote': {
      const body = block.blocks && block.blocks.length > 0
        ? block.blocks.map((child, idx) => (
          <RenderBlock key={idx} block={child} path={`${path}.${idx}`} ctx={ctx} />
        ))
        : renderInlineContent(block.text, inlineOpts);

      if (block.alert) {
        return (
          <div className="markdown-view__alert" data-alert={block.alert} role="note">
            <p className="markdown-view__alert-title">
              {renderAlertIcon(block.alert)}
              <span>{labels.alerts[block.alert]}</span>
            </p>
            <div className="markdown-view__alert-body">{body}</div>
          </div>
        );
      }
      return <blockquote>{body}</blockquote>;
    }
    case 'list': {
      const ListTag = block.ordered ? 'ol' : 'ul';
      return (
        <ListTag start={block.ordered && block.start && block.start !== 1 ? block.start : undefined}>
          {block.items.map((item, itemIdx) => {
            const check = block.checks?.[itemIdx] ?? null;
            const nested = block.children?.[itemIdx] ?? null;
            const isTask = check !== null;
            return (
              <li
                key={itemIdx}
                data-task={isTask ? (check ? 'checked' : 'unchecked') : undefined}
              >
                {isTask ? (
                  <span className="markdown-view__task-row">
                    <span
                      className="markdown-view__task-box"
                      data-checked={check ? 'true' : undefined}
                      aria-hidden="true"
                    >
                      {check ? <Check size={12} /> : null}
                    </span>
                    <span className="markdown-view__task-label">
                      {renderInlineContent(item, inlineOpts)}
                    </span>
                  </span>
                ) : (
                  renderInlineContent(item, inlineOpts)
                )}
                {nested && nested.length > 0
                  ? nested.map((child, childIdx) => (
                    <RenderBlock
                      key={childIdx}
                      block={child}
                      path={`${path}.${itemIdx}.${childIdx}`}
                      ctx={ctx}
                    />
                  ))
                  : null}
              </li>
            );
          })}
        </ListTag>
      );
    }
    case 'table': {
      const explicit = getTableMetadata(block)?.explicitAlignments;
      // Report tables mix counts, rates and durations with missing-value placeholders.
      // Explicit author colons (:---, :---:, ---:) take precedence over numeric heuristics.
      const alignments = block.alignments.map((alignment, column) => {
        if (explicit?.[column]) return alignment;
        const values = block.rows
          .map((row) => row[column].replace(/^[*`]+|[*`]+$/g, ''))
          .filter((value) => value && !['—', 'N/A', '暂无'].includes(value));
        const numeric = values.length > 0 && values.every((value) =>
          /^[+-]?\d[\d,]*(?:\.\d+)?(?:%|ms|s|\/\d+)?$/.test(value),
        );
        return numeric ? 'right' : alignment;
      });
      return (
        <div className="markdown-view__table-wrap">
          <table className="markdown-view__table">
            <thead>
              <tr>
                {block.headers.map((header, colIdx) => (
                  <th key={colIdx} style={{ textAlign: alignments[colIdx] }}>
                    {renderInlineContent(header, inlineOpts)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((row, rowIdx) => (
                <tr key={rowIdx}>
                  {row.map((cell, colIdx) => (
                    <td key={colIdx} style={{ textAlign: alignments[colIdx] }}>
                      {renderInlineContent(cell, inlineOpts)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    }
  }
});

export function renderBlocks(
  blocks: MarkdownBlock[],
  ctx: BlockRenderContext,
): ReactNode {
  return blocks.map((block, index) => (
    <RenderBlock key={index} block={block} path={String(index)} ctx={ctx} />
  ));
}
