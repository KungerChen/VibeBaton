import { ReactFlowProvider, type NodeProps } from '@xyflow/react';
import { act, createElement, type ReactNode } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import { afterEach, describe, expect, test, vi } from 'vitest';
import type {
  BatonApiClient,
  BlueprintCard,
  BrainstormTurnResult,
  ChecklistItem,
  GuidedSession,
  GuidedSessionPatch,
  RecommendedLineup,
  WorkflowRecommendation,
} from '../api/client';
import { MESSAGES } from '../i18n/messages';
import type { LiveRunSnapshot, RunListItem } from '../types/graph';
import {
  GuidedBrainstormStep,
  type GuidedBrainstormApi,
} from '../components/guided/GuidedBrainstormStep';
import { BUILTIN_MODEL_CATALOG } from '../components/guided/GuidedSetupStep';
import {
  GuidedSignOffPanel,
  type GuidedSignOffPanelProps,
  type SignOffLineage,
  type SignOffSummary,
} from '../components/guided/GuidedSignOffPanel';
import {
  useGuidedWorkbenchView,
  type GuidedWorkbenchProps,
} from '../components/guided/GuidedWorkbench';
import { BatonNode, type BatonFlowNode } from '../components/nodes/BatonNode';
import type { ProviderHealth, ReadinessState } from '../components/nodes/readiness';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

const allSources = import.meta.glob<string>(['../**/*.ts', '../**/*.tsx', '../**/*.css'], {
  query: '?raw',
  import: 'default',
  eager: true,
});

function normalizeRelPath(rawPath: string): string {
  return rawPath.replace(/\\/g, '/').replace(/^\.\.\//, '');
}

const sourceEntries = Object.entries(allSources)
  .map(([rawPath, content]) => {
    const relPath = normalizeRelPath(rawPath);
    // Vitest's default `css: false` stubs `.css?raw` as empty strings in Node; read real CSS text from disk.
    const text = relPath.endsWith('.css') && !content
      ? readFileSync(new URL(`../${relPath}`, import.meta.url), 'utf8')
      : content;
    return [relPath, text] as const;
  })
  .sort(([a], [b]) => a.localeCompare(b));

const nonTestSources = sourceEntries.filter(([path]) => !/\.test\.tsx?$/.test(path));
const cssSources = nonTestSources.filter(([path]) => path.endsWith('.css'));
const tsSources = nonTestSources.filter(([path]) => path.endsWith('.ts') || path.endsWith('.tsx'));
const indexCssRaw = nonTestSources.find(([path]) => path === 'index.css')?.[1] ?? '';

// ---------------------------------------------------------------------------
// CSS & TS parsing helpers
// ---------------------------------------------------------------------------

interface CssRule {
  selector: string;
  body: string;
}

function stripCssComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, '');
}

/**
 * Strip JS/TS comments without mangling string/template literals or URLs (`https://`).
 */
function stripTsComments(code: string): string {
  let out = '';
  let i = 0;
  const len = code.length;
  while (i < len) {
    const ch = code[i];
    const next = code[i + 1];
    if (ch === "'" || ch === '"' || ch === '`') {
      const quote = ch;
      out += ch;
      i += 1;
      while (i < len) {
        const c = code[i];
        out += c;
        if (c === '\\') {
          i += 1;
          if (i < len) out += code[i];
          i += 1;
          continue;
        }
        if (c === quote) {
          i += 1;
          break;
        }
        i += 1;
      }
      continue;
    }
    if (ch === '/' && next === '/') {
      i += 2;
      while (i < len && code[i] !== '\n') i += 1;
      continue;
    }
    if (ch === '/' && next === '*') {
      i += 2;
      while (i < len && !(code[i] === '*' && code[i + 1] === '/')) i += 1;
      i += 2;
      out += ' ';
      continue;
    }
    out += ch;
    i += 1;
  }
  return out;
}

/**
 * Parse top-level CSS blocks `{ selector, body }` with balanced braces.
 */
function parseTopLevelCssBlocks(css: string): CssRule[] {
  const clean = stripCssComments(css);
  const blocks: CssRule[] = [];
  let i = 0;
  const len = clean.length;
  while (i < len) {
    const open = clean.indexOf('{', i);
    if (open === -1) break;
    let selector = clean.slice(i, open).trim();
    // Skip leading at-statements like `@import "...";` or `@custom-variant ...;`
    const lastSemi = selector.lastIndexOf(';');
    if (lastSemi !== -1) selector = selector.slice(lastSemi + 1).trim();

    let depth = 1;
    let j = open + 1;
    while (j < len && depth > 0) {
      if (clean[j] === '{') depth += 1;
      else if (clean[j] === '}') depth -= 1;
      j += 1;
    }
    const body = clean.slice(open + 1, j - 1);
    if (selector) blocks.push({ selector, body });
    i = j;
  }
  return blocks;
}

/**
 * Remove nested rule blocks (and their selector preludes) while preserving declarations
 * that belong to the enclosing rule.
 */
function stripNestedCssBlocks(body: string): string {
  let result = '';
  let depth = 0;
  let declaration = '';
  for (const ch of body) {
    if (ch === '{') {
      if (depth === 0) declaration = '';
      depth += 1;
      continue;
    }
    if (ch === '}') {
      if (depth > 0) depth -= 1;
      continue;
    }
    if (depth > 0) continue;
    if (ch === ';') {
      result += `${declaration};`;
      declaration = '';
      continue;
    }
    declaration += ch;
  }
  if (declaration.trim()) result += declaration;
  return result;
}

/**
 * Flatten CSS into leaf rule blocks, excluding keyframe selectors by default.
 */
function parseLeafCssRules(css: string, includeKeyframes = false): CssRule[] {
  const result: CssRule[] = [];
  for (const block of parseTopLevelCssBlocks(css)) {
    const sel = block.selector.trim();
    if (!includeKeyframes && /^@(?:keyframes|-webkit-keyframes)\b/i.test(sel)) continue;
    if (sel.startsWith('@') && block.body.includes('{')) {
      result.push(...parseLeafCssRules(block.body, includeKeyframes));
    } else if (block.body.includes('{')) {
      // Nested CSS rules: collect inner rules plus own top-level declarations
      const inner = parseLeafCssRules(block.body, includeKeyframes);
      const ownDeclarations = stripNestedCssBlocks(block.body);
      if (ownDeclarations.trim()) result.push({ selector: sel, body: ownDeclarations });
      result.push(...inner);
    } else {
      result.push(block);
    }
  }
  return result;
}

function parseDeclarations(body: string): Array<readonly [string, string]> {
  const pairs: Array<readonly [string, string]> = [];
  for (const raw of body.split(';')) {
    const trimmed = raw.trim();
    if (!trimmed) continue;
    const colon = trimmed.indexOf(':');
    if (colon === -1) continue;
    const prop = trimmed.slice(0, colon).trim();
    const val = trimmed.slice(colon + 1).trim();
    pairs.push([prop, val]);
  }
  return pairs;
}

function selectorMatchesToken(selector: string, target: string): boolean {
  return selector
    .split(',')
    .map((part) => part.trim())
    .some((part) => part === target || part.replace(/"/g, "'") === target);
}

function extractTokenMaps(css: string) {
  const blocks = parseTopLevelCssBlocks(css);
  const rootVars: Record<string, string> = {};
  const lightVars: Record<string, string> = {};
  const darkVars: Record<string, string> = {};
  const themeInlineVars: Record<string, string> = {};

  for (const block of blocks) {
    if (selectorMatchesToken(block.selector, ':root')) {
      for (const [prop, val] of parseDeclarations(block.body)) {
        if (prop.startsWith('--')) rootVars[prop] = val;
      }
    }
    if (selectorMatchesToken(block.selector, "[data-theme='light']")) {
      for (const [prop, val] of parseDeclarations(block.body)) {
        if (prop.startsWith('--')) lightVars[prop] = val;
      }
    }
    if (selectorMatchesToken(block.selector, "[data-theme='dark']")) {
      for (const [prop, val] of parseDeclarations(block.body)) {
        if (prop.startsWith('--')) darkVars[prop] = val;
      }
    }
    if (/^@theme\s+inline$/i.test(block.selector.trim())) {
      for (const [prop, val] of parseDeclarations(block.body)) {
        if (prop.startsWith('--')) themeInlineVars[prop] = val;
      }
    }
  }

  return { rootVars, lightVars, darkVars, themeInlineVars };
}

function resolveColorHex(vars: Record<string, string>, tokenName: string, depth = 0): string {
  if (depth > 8) throw new Error(`Cyclic CSS variable reference at ${tokenName}`);
  const raw = vars[tokenName];
  if (!raw) throw new Error(`Missing CSS token: ${tokenName}`);
  const varMatch = /^var\(\s*(--[a-zA-Z0-9_-]+)\s*\)$/.exec(raw.trim());
  if (varMatch) return resolveColorHex(vars, varMatch[1], depth + 1);
  return raw.trim();
}

function parseHexRgb(hex: string): readonly [number, number, number] {
  const m = /^#([0-9a-fA-F]{6})$/.exec(hex.trim());
  if (!m) throw new Error(`Expected 6-digit hex colour, got "${hex}"`);
  const value = m[1];
  return [
    parseInt(value.slice(0, 2), 16),
    parseInt(value.slice(2, 4), 16),
    parseInt(value.slice(4, 6), 16),
  ];
}

function relativeLuminance(hex: string): number {
  const [r, g, b] = parseHexRgb(hex).map((channel) => {
    const srgb = channel / 255;
    return srgb <= 0.04045 ? srgb / 12.92 : ((srgb + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrastRatio(hexA: string, hexB: string): number {
  const lumA = relativeLuminance(hexA);
  const lumB = relativeLuminance(hexB);
  const lighter = Math.max(lumA, lumB);
  const darker = Math.min(lumA, lumB);
  return (lighter + 0.05) / (darker + 0.05);
}

// ---------------------------------------------------------------------------
// 1. Token definitions in web/src/index.css
// ---------------------------------------------------------------------------

const STATUS_NAMES = ['progress', 'passed', 'waiting', 'failed', 'idle'] as const;
const NEUTRAL_AND_DECOR_TOKENS = [
  '--primary',
  '--selected-bg',
  '--selected-fg',
  '--selected-border',
  '--ring',
  '--decor-tier',
] as const;

describe('Token definitions in web/src/index.css', () => {
  const { rootVars, lightVars, darkVars, themeInlineVars } = extractTokenMaps(indexCssRaw);

  test(':root defines the five type-size tokens and none is smaller than 12px', () => {
    expect(rootVars['--fs-stage']).toBe('1.25rem');
    expect(rootVars['--fs-title']).toBe('0.9375rem');
    expect(rootVars['--fs-body']).toBe('0.8125rem');
    expect(rootVars['--fs-meta']).toBe('0.75rem');
    expect(rootVars['--fs-badge']).toBe('0.75rem');

    const fsEntries = Object.entries(rootVars).filter(([name]) => name.startsWith('--fs-'));
    expect(fsEntries.length).toBeGreaterThanOrEqual(5);
    for (const [name, value] of fsEntries) {
      const remMatch = /^(\d+(?:\.\d+)?)rem$/.exec(value);
      expect(remMatch, `${name} should use rem units, got ${value}`).not.toBeNull();
      const px = Number.parseFloat(remMatch![1]) * 16;
      expect(px, `${name} (${value}) must be >= 12px`).toBeGreaterThanOrEqual(12);
    }
  });

  test(':root defines the three font-weight tokens (400, 500, 600)', () => {
    expect(rootVars['--fw-regular']).toBe('400');
    expect(rootVars['--fw-medium']).toBe('500');
    expect(rootVars['--fw-strong']).toBe('600');
  });

  test('@theme inline resets default scales and maps only the five sizes and three weights', () => {
    expect(themeInlineVars['--text-*']).toBe('initial');
    expect(themeInlineVars['--font-weight-*']).toBe('initial');

    const textMappings = Object.fromEntries(
      Object.entries(themeInlineVars).filter(([name]) => name.startsWith('--text-') && name !== '--text-*'),
    );
    expect(textMappings).toEqual({
      '--text-2xs': 'var(--fs-badge)',
      '--text-xs': 'var(--fs-meta)',
      '--text-sm': 'var(--fs-body)',
      '--text-lg': 'var(--fs-title)',
      '--text-xl': 'var(--fs-stage)',
    });

    const weightMappings = Object.fromEntries(
      Object.entries(themeInlineVars).filter(
        ([name]) => name.startsWith('--font-weight-') && name !== '--font-weight-*',
      ),
    );
    expect(weightMappings).toEqual({
      '--font-weight-normal': 'var(--fw-regular)',
      '--font-weight-medium': 'var(--fw-medium)',
      '--font-weight-semibold': 'var(--fw-strong)',
    });
  });

  test.each([
    ['light', lightVars],
    ['dark', darkVars],
  ] as const)('%s theme defines all status hex tokens and distinct neutral/decor tokens', (themeName, vars) => {
    const statusHexSet = new Set<string>();
    for (const status of STATUS_NAMES) {
      for (const suffix of ['', '-soft', '-border'] as const) {
        const key = `--status-${status}${suffix}`;
        const value = vars[key];
        expect(value, `${themeName} missing ${key}`).toBeDefined();
        expect(value, `${themeName} ${key} must be 6-digit #rrggbb hex`).toMatch(/^#[0-9a-fA-F]{6}$/);
        statusHexSet.add(value.toLowerCase());
      }
    }

    for (const token of [...NEUTRAL_AND_DECOR_TOKENS, '--primary-foreground']) {
      expect(vars[token], `${themeName} missing ${token}`).toBeDefined();
    }

    for (const token of NEUTRAL_AND_DECOR_TOKENS) {
      const resolved = resolveColorHex(vars, token);
      expect(resolved, `${themeName} ${token} must resolve to a 6-digit hex`).toMatch(/^#[0-9a-fA-F]{6}$/);
      expect(
        statusHexSet.has(resolved.toLowerCase()),
        `${themeName} ${token} (${resolved}) must not equal any --status-* token`,
      ).toBe(false);
    }
  });

  test.each([
    ['light', lightVars],
    ['dark', darkVars],
  ] as const)('%s theme defines --warning/--error/--success aliases and --divider from --border', (themeName, vars) => {
    const aliases = [
      ['--warning', '--status-waiting'],
      ['--error', '--status-failed'],
      ['--success', '--status-passed'],
    ] as const;
    for (const [alias, statusToken] of aliases) {
      expect(vars[alias], `${themeName} missing ${alias}`).toBe(`var(${statusToken})`);
      expect(
        resolveColorHex(vars, alias),
        `${themeName} ${alias} must resolve to ${statusToken}`,
      ).toBe(resolveColorHex(vars, statusToken));
    }
    expect(vars['--divider'], `${themeName} missing --divider`).toBe(
      'color-mix(in srgb, var(--border) 60%, transparent)',
    );
  });
});

// ---------------------------------------------------------------------------
// 2. WCAG 2.1 contrast ratios in both light and dark themes
// ---------------------------------------------------------------------------

describe('WCAG 2.1 contrast ratios in light and dark themes', () => {
  const { lightVars, darkVars } = extractTokenMaps(indexCssRaw);

  test.each([
    ['light', lightVars],
    ['dark', darkVars],
  ] as const)('%s theme status, primary, selected and ring tokens satisfy WCAG contrast', (themeName, vars) => {
    const background = resolveColorHex(vars, '--background');
    const card = resolveColorHex(vars, '--card');

    for (const status of STATUS_NAMES) {
      const fg = resolveColorHex(vars, `--status-${status}`);
      const soft = resolveColorHex(vars, `--status-${status}-soft`);
      expect(
        contrastRatio(fg, background),
        `${themeName} --status-${status} (${fg}) vs --background (${background})`,
      ).toBeGreaterThanOrEqual(4.5);
      expect(
        contrastRatio(fg, card),
        `${themeName} --status-${status} (${fg}) vs --card (${card})`,
      ).toBeGreaterThanOrEqual(4.5);
      expect(
        contrastRatio(fg, soft),
        `${themeName} --status-${status} (${fg}) vs --status-${status}-soft (${soft})`,
      ).toBeGreaterThanOrEqual(4.5);
    }

    const primary = resolveColorHex(vars, '--primary');
    const primaryFg = resolveColorHex(vars, '--primary-foreground');
    expect(
      contrastRatio(primaryFg, primary),
      `${themeName} --primary-foreground vs --primary`,
    ).toBeGreaterThanOrEqual(4.5);

    const selectedBg = resolveColorHex(vars, '--selected-bg');
    const selectedFg = resolveColorHex(vars, '--selected-fg');
    expect(
      contrastRatio(selectedFg, selectedBg),
      `${themeName} --selected-fg vs --selected-bg`,
    ).toBeGreaterThanOrEqual(4.5);

    // Help text and placeholders sit on cards and on selected rows; an off switch is only an outline.
    const muted = resolveColorHex(vars, '--muted');
    for (const [name, surface] of [['--card', card], ['--muted', muted], ['--selected-bg', selectedBg]] as const) {
      expect(contrastRatio(resolveColorHex(vars, '--muted-foreground'), surface), `${themeName} --muted-foreground vs ${name}`)
        .toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(resolveColorHex(vars, '--switch-off'), surface), `${themeName} --switch-off vs ${name}`)
        .toBeGreaterThanOrEqual(3.0);
    }

    const ring = resolveColorHex(vars, '--ring');
    expect(
      contrastRatio(ring, background),
      `${themeName} --ring vs --background`,
    ).toBeGreaterThanOrEqual(3.0);
    expect(
      contrastRatio(ring, card),
      `${themeName} --ring vs --card`,
    ).toBeGreaterThanOrEqual(3.0);
    expect(
      contrastRatio(ring, resolveColorHex(vars, '--canvas-bg')),
      `${themeName} --ring vs --canvas-bg`,
    ).toBeGreaterThanOrEqual(3.0);
  });
});

// ---------------------------------------------------------------------------
// 3. Source scan across all non-test .css, .ts, .tsx files under web/src
// ---------------------------------------------------------------------------

const ALLOWED_CSS_FONT_SIZES = new Set([
  'var(--fs-stage)',
  'var(--fs-title)',
  'var(--fs-body)',
  'var(--fs-meta)',
  'var(--fs-badge)',
  'inherit',
]);

const ALLOWED_CSS_FONT_WEIGHTS = new Set([
  'var(--fw-regular)',
  'var(--fw-medium)',
  'var(--fw-strong)',
  'inherit',
]);

const STATUS_ALIASES = {
  '--warning': '--status-waiting',
  '--error': '--status-failed',
  '--success': '--status-passed',
} as const;

function containsCssToken(text: string, token: string): boolean {
  const escaped = token.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`(?:^|[^\\w-])${escaped}(?![\\w-])`).test(text);
}

function referencesStatusColor(text: string, statusToken: string): boolean {
  if (text.includes(statusToken)) return true;
  return Object.entries(STATUS_ALIASES)
    .some(([alias, target]) => target === statusToken && containsCssToken(text, alias));
}

function referencesAnyStatusColor(text: string): boolean {
  return text.includes('--status-')
    || Object.keys(STATUS_ALIASES).some((alias) => containsCssToken(text, alias));
}

type StatusColorToken = '--status-passed' | '--status-waiting';

const BADGE_SELECTOR_RE = /badge|pill|count|tag|chip|status|kbd|live|shortcut/i;
const FORBIDDEN_STATUS_SELECTOR_RE =
  /tier|squircle|port-tag|handle|difficulty|preset|readiness--ready|data-all-done|data-passed/;
const STATUS_PASSED_ALLOWED_FILES = new Set([
  'index.css',
  'components/ui/badge.tsx',
  'components/guided/BottomDock.css',
  'components/guided/HandoffCard.css',
  'components/guided/EvidenceMatrix.css',
  'components/guided/GuidedSignOffPanel.css',
]);
const STATUS_WAITING_ALLOWED_FILES = new Set([
  'index.css',
  'components/ui/badge.tsx',
  // The live minimap marks the steps that wait for a person's decision.
  'components/CanvasWorkspace.tsx',
  'components/guided/CliSummaryBar.css',
  'components/guided/ContextDrawer.css',
  'components/guided/DecisionInbox.css',
  'components/guided/GuidedDecisionModal.css',
  'components/guided/GuidedSetupStep.css',
  'components/guided/GuidedWorkbench.css',
  'components/guided/LineageSummary.css',
  'components/guided/NodeDetailDrawer.css',
  'components/guided/ReadinessCapsule.css',
]);

const LEGACY_STATUS_ALIAS_DECLARATIONS = [
  {
    path: 'components/ui/MarkdownView.css',
    selector: ".markdown-view__code[data-copy-style='icon'] .markdown-view__copy[data-copied='true']",
    property: 'color',
    value: 'var(--success, var(--foreground))',
    statusToken: '--status-passed',
  },
  {
    path: 'components/assistant/assistantMetrics.css',
    selector: ".assistant-compact-banner__bar[data-presentation='done'] .assistant-compact-banner__dot",
    property: 'background',
    value: 'var(--success)',
    statusToken: '--status-passed',
  },
  {
    path: 'components/assistant/assistantMetrics.css',
    selector: '.assistant-quota-meter__fill[data-low]',
    property: 'background',
    value: 'var(--warning)',
    statusToken: '--status-waiting',
  },
  {
    path: 'components/assistant/assistantMetrics.css',
    selector: '.assistant-compact-banner__dot',
    property: 'background',
    value: 'var(--warning)',
    statusToken: '--status-waiting',
  },
  {
    path: 'components/assistant/AssistantToolbar.css',
    selector: '.assistant-tools__meters [data-alert="true"]',
    property: 'color',
    value: 'var(--warning)',
    statusToken: '--status-waiting',
  },
  {
    path: 'components/assistant/AssistantToolbar.css',
    selector: '.assistant-tools__rows button > span[data-warning="true"]:last-child',
    property: 'color',
    value: 'var(--warning)',
    statusToken: '--status-waiting',
  },
] as const;

const LEGACY_STATUS_ALIAS_SNIPPETS = [
  {
    path: 'components/assistant/ContextPopover.tsx',
    snippet: 'className="assistant-context-meter__tick absolute inset-y-0 w-0.5 rounded-full bg-[var(--warning)]"',
    statusToken: '--status-waiting',
  },
] as const;

function statusAliasFileViolations(
  path: string,
  raw: string,
  statusToken: StatusColorToken,
  allowedFiles: ReadonlySet<string>,
): string[] {
  if (allowedFiles.has(path)) return [];

  if (path.endsWith('.css')) {
    const remaining = new Map<string, number>();
    for (const allowance of LEGACY_STATUS_ALIAS_DECLARATIONS) {
      if (allowance.statusToken !== statusToken) continue;
      const key = [allowance.path, allowance.selector, allowance.property, allowance.value].join('\u0000');
      remaining.set(key, (remaining.get(key) ?? 0) + 1);
    }
    // Count across the entire file, including keyframes and unparsed at-rules.
    const clean = stripCssComments(raw);
    const alias = statusToken === '--status-passed' ? '--success' : '--warning';
    let unmatched = clean.match(new RegExp(`(?<![\\w-])${alias}(?![\\w-])`, 'g'))?.length ?? 0;
    for (const rule of parseLeafCssRules(raw)) {
      for (const [property, value] of parseDeclarations(rule.body)) {
        if (!referencesStatusColor(value, statusToken)) continue;
        const key = [path, rule.selector, property, value].join('\u0000');
        const left = remaining.get(key) ?? 0;
        if (left > 0) {
          remaining.set(key, left - 1);
          unmatched -= 1;
        }
      }
    }
    return clean.includes(statusToken) || unmatched !== 0
      ? [`${path}: unexpected reference to ${statusToken} or ${alias}`]
      : [];
  }

  let clean = stripTsComments(raw);
  for (const allowance of LEGACY_STATUS_ALIAS_SNIPPETS) {
    if (allowance.path !== path || allowance.statusToken !== statusToken) continue;
    const index = clean.indexOf(allowance.snippet);
    if (index !== -1) {
      clean = `${clean.slice(0, index)}${clean.slice(index + allowance.snippet.length)}`;
    }
  }
  return referencesStatusColor(clean, statusToken)
    ? [`${path}: references ${statusToken} outside the approved legacy snippet`]
    : [];
}

describe('Source scan across web/src', () => {
  test('CSS font-size and font-weight declarations use only the five size tokens and three weight tokens', () => {
    const violations: string[] = [];

    for (const [path, raw] of cssSources) {
      const rules = parseLeafCssRules(raw);
      for (const rule of rules) {
        if (
          path === 'index.css'
          && (selectorMatchesToken(rule.selector, ':root')
            || selectorMatchesToken(rule.selector, "[data-theme='light']")
            || selectorMatchesToken(rule.selector, "[data-theme='dark']")
            || /^@theme\s+inline$/i.test(rule.selector.trim()))
        ) {
          continue;
        }

        const decls = parseDeclarations(rule.body);
        for (const [prop, rawVal] of decls) {
          const val = rawVal.replace(/\s*!important\s*$/i, '').trim();
          if (prop === 'font-size' && !ALLOWED_CSS_FONT_SIZES.has(val)) {
            violations.push(`${path} (${rule.selector}): font-size: ${val}`);
          }
          if (prop === 'font-weight' && !ALLOWED_CSS_FONT_WEIGHTS.has(val)) {
            violations.push(`${path} (${rule.selector}): font-weight: ${val}`);
          }
          if (prop === 'font' && val !== 'inherit') {
            violations.push(`${path} (${rule.selector}): font shorthand: ${val}`);
          }
          if (rawVal.includes('--fs-badge') && !BADGE_SELECTOR_RE.test(rule.selector)) {
            violations.push(`${path} (${rule.selector}): --fs-badge used outside badge/pill/status selector`);
          }
        }
      }
    }

    expect(violations).toEqual([]);
  });

  test('no text-transform: uppercase in any CSS file', () => {
    const violations: string[] = [];
    for (const [path, raw] of cssSources) {
      const clean = stripCssComments(raw);
      if (/text-transform\s*:\s*uppercase\b/i.test(clean)) {
        violations.push(path);
      }
    }
    expect(violations).toEqual([]);
  });

  test('TS/TSX files contain no inline fontSize/fontWeight, arbitrary/unmapped Tailwind sizes, forbidden weights, or uppercase classes', () => {
    const violations: string[] = [];

    for (const [path, raw] of tsSources) {
      const code = stripTsComments(raw);
      if (/\b(?:fontSize|fontWeight)\b/.test(code)) {
        violations.push(`${path}: fontSize/fontWeight identifier`);
      }
      if (/['"]font-(?:size|weight)['"]/.test(code) || /\bfont-(?:size|weight)\s*=/.test(code)) {
        violations.push(`${path}: inline font-size/font-weight style key or attribute`);
      }
      if (/\btext-\[[^\]]*(?:px|rem|em)\]/.test(code)) {
        violations.push(`${path}: arbitrary Tailwind text-[...] font size`);
      }
      if (/\btext-(?:base|md|[2-9]xl)\b/.test(code)) {
        violations.push(`${path}: unmapped Tailwind text size class`);
      }
      if (/\bfont-(?:thin|extralight|light|bold|extrabold|black)\b/.test(code) || /\bfont-\[[^\]]+\]/.test(code)) {
        violations.push(`${path}: forbidden Tailwind font weight class`);
      }
      if (/\buppercase\b/.test(code)) {
        violations.push(`${path}: uppercase utility class`);
      }
    }

    expect(violations).toEqual([]);
  });

  test('zero legacy palette CSS variables and zero Tailwind palette colour utilities', () => {
    const legacyVarHits: string[] = [];
    const tailwindPaletteHits: string[] = [];

    for (const [path, raw] of nonTestSources) {
      const clean = path.endsWith('.css') ? stripCssComments(raw) : stripTsComments(raw);
      const legacyMatch = clean.match(/var\(--(?:sky|emerald|amber|rose|violet|indigo|teal|slate)\b/g);
      if (legacyMatch) {
        legacyVarHits.push(`${path}: ${[...new Set(legacyMatch)].join(', ')}`);
      }
      const twMatch = clean.match(
        /\b(?:text|bg|border|ring|fill|stroke)-(?:red|green|blue|sky|emerald|amber|rose|yellow|orange|violet|indigo|teal|slate)-\d+\b/g,
      );
      if (twMatch) {
        tailwindPaletteHits.push(`${path}: ${[...new Set(twMatch)].join(', ')}`);
      }
    }

    expect(legacyVarHits).toEqual([]);
    expect(tailwindPaletteHits).toEqual([]);
  });

  test('zero raw hex or rgb/rgba colour literals outside index.css and BrandMark.tsx', () => {
    const colourHits: string[] = [];

    for (const [path, raw] of nonTestSources) {
      if (path === 'index.css' || path === 'components/ui/BrandMark.tsx') continue;
      const clean = path.endsWith('.css') ? stripCssComments(raw) : stripTsComments(raw);
      const hexMatches = clean.match(/(?:^|[:\s,'"(])#[0-9a-fA-F]{3,8}\b/gm);
      if (hexMatches) {
        colourHits.push(`${path}: ${hexMatches.map((s) => s.trim()).join(', ')}`);
      }
      const rgbMatches = clean.match(/\brgba?\(/g);
      if (rgbMatches) {
        colourHits.push(`${path}: ${rgbMatches.join(', ')}`);
      }
    }

    expect(colourHits).toEqual([]);
  });

  test('no non-status CSS rule (tier, squircle, port-tag, handle, difficulty, preset, readiness--ready, data-all-done, data-passed) references --status- or its semantic aliases', () => {
    const violations: string[] = [];

    for (const [path, raw] of cssSources) {
      for (const rule of parseLeafCssRules(raw)) {
        if (FORBIDDEN_STATUS_SELECTOR_RE.test(rule.selector) && referencesAnyStatusColor(rule.body)) {
          violations.push(`${path} (${rule.selector})`);
        }
      }
    }

    expect(violations).toEqual([]);
  });

  test('AssistantRoot.css no longer shadows the global --warning/--error/--success aliases', () => {
    const assistantRootCss = cssSources.find(([path]) => path === 'components/assistant/AssistantRoot.css')?.[1] ?? '';
    const shadowedAliases = (css: string) => Array.from(
      stripCssComments(css).matchAll(/(?:^|[{};])\s*(--warning|--error|--success)\s*:/g),
      (match) => match[1],
    );

    expect(assistantRootCss).toContain('.assistant-root');
    expect(shadowedAliases(assistantRootCss)).toEqual([]);

    expect(shadowedAliases('.assistant-root { --error: var(--primary); & .child { color: inherit; } }')).toEqual([
      '--error',
    ]);
    for (const alias of ['--warning', '--error', '--success'] as const) {
      expect(shadowedAliases(`.assistant-root { @media print { ${alias}: red; & .child { color: inherit; } } }`))
        .toEqual([alias]);
      expect(
        shadowedAliases(`.assistant-root { ${alias}: var(--primary); & .child { color: inherit; } }`),
        alias,
      ).toEqual([alias]);
      expect(
        shadowedAliases(`.assistant-root { & .child { color: inherit; } ${alias}: var(--primary); }`),
        alias,
      ).toEqual([alias]);
      expect(
        shadowedAliases(`.assistant-root { & .child { ${alias}: var(--primary); color: inherit; } }`),
        alias,
      ).toEqual([alias]);
    }
    expect(shadowedAliases(`
      /* .assistant-root { --warning: var(--primary); --error: var(--primary); --success: var(--primary); } */
      .assistant-root {
        --info: var(--status-progress);
        color: var(--warning);
        background: var(--error, var(--status-failed));
        border-color: var(--success);
      }
    `)).toEqual([]);
  });

  test('--status-passed and its --success alias are restricted to the allowed files and only [data-verification="passed"] in GuidedSignOffPanel.css', () => {
    const disallowedFiles: string[] = [];
    const signOffViolations: string[] = [];

    for (const [path, raw] of nonTestSources) {
      disallowedFiles.push(
        ...statusAliasFileViolations(path, raw, '--status-passed', STATUS_PASSED_ALLOWED_FILES),
      );

      if (path === 'components/guided/GuidedSignOffPanel.css') {
        for (const rule of parseLeafCssRules(raw)) {
          if (
            referencesStatusColor(rule.body, '--status-passed')
            && !/\[data-verification=['"]passed['"]\]/.test(rule.selector)
          ) {
            signOffViolations.push(rule.selector);
          }
        }
      }
    }

    expect(disallowedFiles).toEqual([]);
    expect(signOffViolations).toEqual([]);
  });

  test('--status-waiting and its --warning alias are restricted to waiting-for-person surfaces (never escalation, cooldown, or import warnings)', () => {
    const disallowedWaitingFiles: string[] = [];
    const selectorOrVarViolations: string[] = [];

    for (const [path, raw] of nonTestSources) {
      disallowedWaitingFiles.push(
        ...statusAliasFileViolations(path, raw, '--status-waiting', STATUS_WAITING_ALLOWED_FILES),
      );
      const clean = path.endsWith('.css') ? stripCssComments(raw) : stripTsComments(raw);
      if (path.endsWith('.css')) {
        for (const rule of parseLeafCssRules(raw)) {
          if (referencesStatusColor(rule.body, '--status-waiting') && /escalat|cooldown|guided-setup__next/i.test(rule.selector)) {
            selectorOrVarViolations.push(`${path} (${rule.selector})`);
          }
          for (const [prop, val] of parseDeclarations(rule.body)) {
            if (referencesStatusColor(val, '--status-waiting') && /escalat|cooldown/i.test(prop)) {
              selectorOrVarViolations.push(`${path} (${prop}: ${val})`);
            }
          }
        }
      } else if (/escalated?\s*:\s*['"]waiting['"]/.test(clean) || /redactionClean\s*\?\s*['"][^'"]+['"]\s*:\s*['"]waiting['"]/.test(clean)) {
        selectorOrVarViolations.push(`${path}: non-human 'waiting' badge variant`);
      }
    }

    expect(disallowedWaitingFiles).toEqual([]);
    expect(selectorOrVarViolations).toEqual([]);
  });

  for (const prefix of ['@keyframes', '@-webkit-keyframes']) {
    for (const [token, alias, allowed] of [
      ['--status-passed', '--success', STATUS_PASSED_ALLOWED_FILES],
      ['--status-waiting', '--warning', STATUS_WAITING_ALLOWED_FILES],
    ] as const) {
      for (const name of [token, alias]) {
        test(`file scan rejects ${name} in ${prefix}`, () => {
          const css = `${prefix} example { to { color: var(${name}); } }`;
          expect(statusAliasFileViolations('components/assistant/AssistantRoot.css', css, token, allowed))
            .not.toEqual([]);
        });
      }
    }
  }

  test('legacy status alias exemptions allow only the exact existing declarations and snippets, once each', () => {
    const allowedSamples = [
      [
        'components/ui/MarkdownView.css',
        ".markdown-view__code[data-copy-style='icon'] .markdown-view__copy[data-copied='true'] { color: var(--success, var(--foreground)); }",
        '--status-passed',
        STATUS_PASSED_ALLOWED_FILES,
      ],
      [
        'components/assistant/assistantMetrics.css',
        ".assistant-compact-banner__bar[data-presentation='done'] .assistant-compact-banner__dot { background: var(--success); }",
        '--status-passed',
        STATUS_PASSED_ALLOWED_FILES,
      ],
      [
        'components/assistant/assistantMetrics.css',
        '.assistant-quota-meter__fill[data-low] { background: var(--warning); }',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/assistantMetrics.css',
        '.assistant-compact-banner__dot { background: var(--warning); }',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/AssistantToolbar.css',
        '.assistant-tools__meters [data-alert="true"] { color: var(--warning); }',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/AssistantToolbar.css',
        '.assistant-tools__rows button > span[data-warning="true"]:last-child { color: var(--warning); opacity: 1; }',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/ContextPopover.tsx',
        '<span className="assistant-context-meter__tick absolute inset-y-0 w-0.5 rounded-full bg-[var(--warning)]" />',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
    ] as const;
    for (const [path, raw, statusToken, allowedFiles] of allowedSamples) {
      expect(statusAliasFileViolations(path, raw, statusToken, allowedFiles), `${path}: ${raw}`).toEqual([]);
    }

    const rejectedSamples = [
      [
        'components/ui/MarkdownView.css',
        ".markdown-view__code[data-copy-style='icon'] .markdown-view__copy[data-copied='true'] { color: var(--success, var(--foreground)); }\n.example { color: var(--status-passed); }",
        '--status-passed',
        STATUS_PASSED_ALLOWED_FILES,
      ],
      [
        'components/ui/MarkdownView.css',
        '.example { color: var(--success); }',
        '--status-passed',
        STATUS_PASSED_ALLOWED_FILES,
      ],
      [
        'components/assistant/assistantMetrics.css',
        '.example { color: var(--status-passed); }',
        '--status-passed',
        STATUS_PASSED_ALLOWED_FILES,
      ],
      [
        'components/assistant/assistantMetrics.css',
        '.example { color: var(--success); }',
        '--status-passed',
        STATUS_PASSED_ALLOWED_FILES,
      ],
      [
        'components/assistant/AssistantToolbar.css',
        '.assistant-tools__meters [data-alert="true"] { color: var(--warning); }\n.example { color: var(--status-waiting); }',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/AssistantToolbar.css',
        '.example { color: var(--warning); }',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/assistantMetrics.css',
        '.example { color: var(--status-waiting); }',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/assistantMetrics.css',
        '.example { color: var(--warning); }',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/ContextPopover.tsx',
        '<span className="example bg-[var(--status-waiting)]" />',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/ContextPopover.tsx',
        '<span className="example bg-[var(--warning)]" />',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
      [
        'components/assistant/ContextPopover.tsx',
        '<span className="assistant-context-meter__tick absolute inset-y-0 w-0.5 rounded-full bg-[var(--warning)]" /><span className="assistant-context-meter__tick absolute inset-y-0 w-0.5 rounded-full bg-[var(--warning)]" />',
        '--status-waiting',
        STATUS_WAITING_ALLOWED_FILES,
      ],
    ] as const;
    for (const [path, raw, statusToken, allowedFiles] of rejectedSamples) {
      expect(statusAliasFileViolations(path, raw, statusToken, allowedFiles), `${path}: ${raw}`).not.toEqual([]);
    }

    expect(statusAliasFileViolations(
      'components/ui/MarkdownView.css',
      ".markdown-view__code[data-copy-style='icon'] .markdown-view__copy[data-copied='true'] { color: var(--success, var(--foreground)); color: var(--success, var(--foreground)); }",
      '--status-passed',
      STATUS_PASSED_ALLOWED_FILES,
    )).not.toEqual([]);
  });

  test('BatonNode, recipePlaza, LeftSidebar and RightInspector do not assign multi-colour tier hexes or status badge variants to difficulty/ready presets', () => {
    const batonNodeSrc = stripTsComments(
      nonTestSources.find(([path]) => path === 'components/nodes/BatonNode.tsx')?.[1] ?? '',
    );
    expect(batonNodeSrc).not.toMatch(/\bTIER_COLORS\b/);
    expect(batonNodeSrc).not.toMatch(/['"]#[0-9a-fA-F]{3,8}['"]/);

    const statusBadgeVariantRe =
      /\b(?:progress|passed|waiting|failed|idle|success|warning|info|destructive)\b/;

    const recipePlazaSrc = stripTsComments(
      nonTestSources.find(([path]) => path === 'components/recipePlaza.ts')?.[1] ?? '',
    );
    const getPresetBadgesBody =
      /export function getPresetBadges[\s\S]*?\n\}/.exec(recipePlazaSrc)?.[0] ?? recipePlazaSrc;
    expect(getPresetBadgesBody).not.toMatch(statusBadgeVariantRe);

    const leftSidebarSrc = stripTsComments(
      nonTestSources.find(([path]) => path === 'components/LeftSidebar.tsx')?.[1] ?? '',
    );
    const difficultyMapBlock =
      /difficultyVariants\s*=[\s\S]*?;/.exec(leftSidebarSrc)?.[0] ?? '';
    expect(difficultyMapBlock).not.toMatch(statusBadgeVariantRe);

    const rightInspectorSrc = stripTsComments(
      nonTestSources.find(([path]) => path === 'components/RightInspector.tsx')?.[1] ?? '',
    );
    const difficultyBadgeBlock =
      /DIFFICULTY_BADGE\b[\s\S]*?;/.exec(rightInspectorSrc)?.[0] ?? '';
    expect(difficultyBadgeBlock).not.toMatch(statusBadgeVariantRe);
  });
});

// ---------------------------------------------------------------------------
// 4. Phase 9 style contract
// ---------------------------------------------------------------------------

// The shared typography, palette and status-token scans above also cover these sheets.
const PHASE_9_CSS = {
  draft: 'components/inspector/wizard/RfcStep.css',
  brainstorm: 'components/guided/GuidedBrainstormStep.css',
  confirm: 'components/guided/CrossReviewConfirmModal.css',
  trace: 'components/guided/PanelTraceSection.css',
  launch: 'components/guided/GuidedLaunchBar.css',
  diagnosis: 'components/guided/FailureDiagnosis.css',
} as const;
const SPACING_PROPERTY = /^(?:(?:row-|column-)?gap|(?:scroll-)?(?:margin|padding)(?:-[a-z-]+)?|inset(?:-[a-z-]+)?|top|right|bottom|left|(?:min-|max-)?height)$/;
const SMALL_CONTROLS = new Set([
  '.rfc-step__action',
  '.rfc-step__format-select',
  '.guided-brainstorm__scenario',
  '.guided-launch-bar__panel-switch input',
]);
const NEUTRAL_SHADOWS = new Set(['none', 'var(--shadow-xs)', 'var(--shadow-sm)', 'var(--shadow-md)', 'var(--shadow-lg)']);
const EMOJI = /\p{Extended_Pictographic}|\p{Emoji_Presentation}|[#*0-9]\uFE0F?\u20E3/gu;
const PRIMARY_CLASS = /^(?:bg-primary(?:\/\S+)?|primary|is-primary|(?:btn|button)-primary|[\w-]+--primary)$/;

function usesGridSpacing(selector: string, value: string): boolean {
  const smallControl = selector.split(',').every((part) => SMALL_CONTROLS.has(part.trim()));
  return value.split(/\s+/).every((part) => {
    if (/^(?:auto|none|normal|inherit|0)$/.test(part)) return true;
    const length = /^([+-]?(?:\d*\.\d+|\d+))(px|rem)$/i.exec(part);
    if (!length) return false;
    const pixels = Number(length[1]) * (length[2].toLowerCase() === 'rem' ? 16 : 1);
    return pixels % 4 === 0 || (smallControl && Math.abs(pixels) === 2);
  });
}

function phase9CssRules(path: string): CssRule[] {
  const raw = cssSources.find(([source]) => source === path)?.[1] ?? '';
  return parseLeafCssRules(raw, true);
}

function forbiddenPhase9Effect(property: string, value: string): boolean {
  return /\bgradient\s*\(/i.test(value)
    || (property === 'box-shadow' && !NEUTRAL_SHADOWS.has(value))
    || property === 'text-shadow'
    || (/^(?:backdrop-)?filter$/.test(property) && /\b(?:drop-shadow|blur)\s*\(/i.test(value))
    || (/^animation(?:-(?:iteration-count|direction))?$/.test(property)
      && /(?:^|[\s,(])(?:infinite|alternate(?:-reverse)?)(?=$|[\s,)])/i.test(value));
}

type JsxTag = { name: string; attributes: ReadonlyMap<string, string> };

function jsxTags(path: string): JsxTag[] {
  const raw = tsSources.find(([source]) => source === path)?.[1] ?? '';
  const source = ts.createSourceFile(path, raw, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const tags: JsxTag[] = [];
  function visit(node: ts.Node) {
    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      tags.push({
        name: node.tagName.getText(source),
        attributes: new Map(node.attributes.properties.filter(ts.isJsxAttribute).map((attribute) => [
          attribute.name.getText(source),
          attribute.initializer?.getText(source) ?? '',
        ])),
      });
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  return tags;
}

function jsxAttributeWords(attributes: ReadonlyMap<string, string>, name: string): string[] {
  return (attributes.get(name) ?? '').split(/[\s'"`(){}\[\],?]+/).filter(Boolean);
}

function isPrimaryButton({ name, attributes }: JsxTag): boolean {
  if (name !== 'button' && name !== 'Button') return false;
  const primary = attributes.get('primary');
  const dataPrimary = attributes.get('data-primary');
  const isFalse = /^(?:\{\s*false\s*\}|['"]false['"])$/;
  return jsxAttributeWords(attributes, 'className').some((word) => PRIMARY_CLASS.test(word))
    || (primary !== undefined && !isFalse.test(primary))
    || (dataPrimary !== undefined && !isFalse.test(dataPrimary))
    || (name === 'Button' && primary === undefined && jsxAttributeWords(attributes, 'variant').includes('default'));
}

describe('Phase 9 style contract', () => {
  test('shared canvas edges expose a tokenized keyboard focus stroke at every zoom', () => {
    const canvasCss = cssSources.find(([path]) => path === 'components/CanvasWorkspace.css')?.[1] ?? '';
    const focusRule = parseLeafCssRules(canvasCss).find(({ selector }) => selectorMatchesToken(
      selector, '.canvas-workspace .react-flow__edge:focus-visible .react-flow__edge-path',
    ));
    const declarations = new Map(parseDeclarations(focusRule?.body ?? ''));
    expect(declarations.get('stroke')).toBe('var(--ring) !important');
    expect(declarations.get('stroke-width')).toBe('4px !important');
    expect(declarations.get('vector-effect')).toBe('non-scaling-stroke');
    expect(declarations.get('opacity')).toBe('1 !important');
    expect(declarations.get('filter')).toBe('none !important');
    expect(declarations.get('transition-property')).toBe('none');
  });

  test.each(Object.values(PHASE_9_CSS))('%s uses grid spacing and restrained effects', (path) => {
    const rules = phase9CssRules(path);
    expect(rules.length, `${path} must be included in the shared CSS scan`).toBeGreaterThan(0);

    const violations: string[] = [];
    for (const { selector, body } of rules) {
      for (const [property, rawValue] of parseDeclarations(body)) {
        const prop = property.toLowerCase().replace(/^-(?:webkit|moz|ms|o)-/, '');
        const value = rawValue.replace(/\s*!important\s*$/i, '').trim();
        if ((SPACING_PROPERTY.test(prop) && !usesGridSpacing(selector, value)) || forbiddenPhase9Effect(prop, value)) {
          violations.push(`${selector} { ${property}: ${rawValue} }`);
        }
      }
    }
    expect(violations, path).toEqual([]);
  });

  test('a 2px nudge belongs only to a small control', () => {
    expect(usesGridSpacing('.rfc-step__action', '0.125rem 8px')).toBe(true);
    expect(usesGridSpacing('.rfc-step__actions', '0.125rem 8px')).toBe(false);
    expect(usesGridSpacing('.rfc-step__action, .rfc-step__actions', '2px')).toBe(false);
    expect(usesGridSpacing('.rfc-step__action', '6px')).toBe(false);
  });

  test.each([
    [PHASE_9_CSS.draft, 'rfc-step__format-elapsed'],
    [PHASE_9_CSS.draft, 'rfc-step__readiness-score'],
    [PHASE_9_CSS.confirm, 'cross-review-confirm__calls'],
    [PHASE_9_CSS.confirm, 'cross-review-confirm__limits-value'],
    [PHASE_9_CSS.launch, 'guided-launch-bar__cross-review-calls'],
  ] as const)('%s renders %s with tabular numerals', (path, className) => {
    expect(jsxTags(path.replace(/\.css$/, '.tsx')).some(({ attributes }) =>
      jsxAttributeWords(attributes, 'className').includes(className),
    ), className).toBe(true);

    const values = phase9CssRules(path)
      .filter(({ selector }) => selectorMatchesToken(selector, `.${className}`))
      .flatMap(({ body }) => parseDeclarations(body))
      .filter(([property]) => property === 'font-variant-numeric')
      .map(([, value]) => value);
    expect(values.length, className).toBeGreaterThan(0);
    for (const value of values) {
      expect(value, className).toMatch(/(?:^|\s)tabular-nums(?:\s|$)/);
    }
  });

  test('Guided and wizard TSX, TS and CSS contain no emoji code points', () => {
    const violations: string[] = [];
    for (const [path, raw] of sourceEntries) {
      if (!/^components\/(?:guided|inspector\/wizard)\//.test(path)) continue;
      for (const [line, text] of raw.split(/\r?\n/).entries()) {
        for (const match of text.match(EMOJI) ?? []) {
          const codePoints = Array.from(match, (character) => `U+${character.codePointAt(0)!.toString(16).toUpperCase()}`);
          violations.push(`${path}:${line + 1} ${codePoints.join(' ')}`);
        }
      }
    }
    expect(violations).toEqual([]);
  });

  test('PanelTraceSection.css uses zero green or passed-state tokens', () => {
    const css = cssSources.find(([path]) => path === PHASE_9_CSS.trace)?.[1] ?? '';
    expect(stripCssComments(css)).not.toMatch(/--status-passed\b|--[\w-]*\b(?:green|emerald|lime|success)\b/i);
  });

  const primarySurfaces = [PHASE_9_CSS.draft, PHASE_9_CSS.confirm].map((path) => path.replace(/\.css$/, '.tsx'));
  test.each(primarySurfaces)('%s surface has at most one primary button', (path) => {
    const tags = jsxTags(path);
    expect(tags.some(({ name }) => name === 'button' || name === 'Button')).toBe(true);
    const primaryButtons = tags.filter(isPrimaryButton).map(({ attributes }) => Object.fromEntries(attributes));
    expect(primaryButtons.length, JSON.stringify(primaryButtons)).toBeLessThanOrEqual(1);
  });
});

describe('Phase 10 approval and deferral surfaces', () => {
  const styles = [
    ['settings/ApprovalPolicyPicker.css', /./],
    ['guided/GuidedSignOffPanel.css', /\.approval-activity\b/],
    ['guided/GuidedLaunchBar.css', /__policy|__hard-floor|__confirm-gates/],
    ['guided/GuidedDecisionModal.css', /__policy|__auto-approve|__effect/],
    ['guided/ContextDrawer.css', /__policy|__deferrals|__check/],
  ] as const;

  test.each(styles)('%s uses neutral colors, grid spacing and no decorative effects', (file, selectors) => {
    const rules = phase9CssRules(`components/${file}`).filter(({ selector }) => selectors.test(selector));
    expect(rules.length).toBeGreaterThan(0);
    const violations = rules.flatMap(({ selector, body }) => parseDeclarations(body).flatMap(([property, value]) => (
      referencesStatusColor(value, '--status-passed')
      || /\banimate-(?:pulse|ping)\b/.test(value)
      || ((SPACING_PROPERTY.test(property) || /^(?:min-)?block-size$/.test(property)) && !usesGridSpacing(selector, value))
      || forbiddenPhase9Effect(property, value)
        ? [`${selector} { ${property}: ${value} }`] : []
    )));
    expect(violations).toEqual([]);
  });

  test('policy counts use tabular numerals and approval components contain no emoji or pulse classes', () => {
    const approvalFiles = /(?:ApprovalPolicyPicker|ProjectDefaults|GuidedWorkbench|GuidedLaunchBar|ContextDrawer|DecisionInbox|GuidedDecisionModal|BriefingRunBlock|GuidedSignOffPanel)\.(?:tsx|css)$/;
    for (const [path, source] of nonTestSources.filter(([name]) => approvalFiles.test(name))) {
      expect(source, path).not.toMatch(EMOJI);
      expect(source, path).not.toMatch(/\b(?:animate-pulse|animate-ping|animation(?:-iteration-count)?\s*:[^;]*\binfinite)\b/);
    }
    for (const [path, selector] of [
      ['components/settings/ApprovalPolicyPicker.css', '.approval-policy-picker__count'],
      ['components/guided/GuidedSignOffPanel.css', '.approval-activity__count dd'],
    ]) {
      const rule = phase9CssRules(path).find(({ selector: name }) => name === selector);
      expect(new Map(parseDeclarations(rule?.body ?? '')).get('font-variant-numeric')).toBe('tabular-nums');
    }
  });
});

// ---------------------------------------------------------------------------
// 5. Assistant project data and persona surfaces
// ---------------------------------------------------------------------------

describe('Phase 15 assistant surfaces', () => {
  const styles = [
    ['assistant/AssistantPanel.css', /^\.assistant-panel/],
    ['assistant/ModeToggle.css', /./],
    ['assistant/MemoryDrawer.css', /./],
    ['assistant/MemoryTab.css', /./],
    ['assistant/LogsTab.css', /./],
    ['assistant/ExportBar.css', /./],
    ['assistant/ConfirmCard.css', /./],
    ['settings/AssistantSettings.css', /./],
    ['settings/PersonaSettings.css', /./],
  ] as const;

  // The approved assistant prototype uses a half grid in the transcript and composer.
  // Pin those values by selector, keeping the 4px check on all other declarations.
  const cursor = ".assistant-panel__message[data-streaming-text='true'] > .markdown-view > p:last-child::after";
  const generatingDot = ".assistant-panel__nav[data-generating='true']::after";
  const approvedDetails: Record<string, Record<string, Record<string, string>>> = {
    'assistant/AssistantPanel.css': {
      '.assistant-panel__header': { padding: '0.625rem 1rem' },
      '.assistant-panel__temporary': { padding: '0.125rem 0.5rem' },
      '.assistant-panel__message': { 'margin-block-start': '0.625rem' },
      '.assistant-panel__message--user': { padding: '0.5rem 0.875rem' },
      '.assistant-panel__message--assistant > .markdown-view': { gap: '0.625rem' },
      '.assistant-panel__message--assistant > .markdown-view :not(pre) > code': { padding: '0.125rem 0.25rem' },
      [cursor]: { height: '0.875rem', 'margin-inline-start': '0.125rem', animation: 'assistant-panel-blink 900ms steps(1) infinite' },
      '.assistant-panel__followups': { 'margin-top': '0.625rem' },
      '.assistant-panel__navigation': { 'inset-block-end': '0.625rem' },
      [generatingDot]: { 'inset-block-start': '2px', 'inset-inline-end': '2px', height: '6px' },
      '.assistant-panel__toast': { 'inset-block-start': '0.625rem', padding: '0.375rem 0.75rem' },
      '.assistant-panel__thinking': { gap: '0.375rem' },
      '.assistant-panel__dots': { 'margin-inline-start': '0.125rem' },
      '.assistant-panel__composer': { padding: '0.625rem 0.75rem' },
      '.assistant-panel__composer-card': { gap: '0.375rem' },
      '.assistant-panel__actions': { gap: '0.375rem' },
      '.assistant-panel__send-stop': { height: '10px' },
    },
    'assistant/ConfirmCard.css': {
      '.assistant-confirm-card__actions > button': { padding: '0.25rem 0.625rem' },
    },
  };

  test.each(styles)('%s follows the spacing grid and uses restrained effects', (file, selectors) => {
    const rules = phase9CssRules(`components/${file}`).filter(({ selector }) => selectors.test(selector));
    expect(rules.length).toBeGreaterThan(0);
    const expected = approvedDetails[file] ?? {};
    const actual: Record<string, Record<string, string>> = {};
    const violations = rules.flatMap(({ selector, body }) => parseDeclarations(body).flatMap(([property, value]) => {
      if (expected[selector]?.[property] !== undefined) {
        expect(value, selector + ' ' + property).toBe(expected[selector][property]);
        (actual[selector] ??= {})[property] = value;
        return [];
      }
      const fillsContainer = /^(?:max-)?height$/.test(property) && value === '100%';
      const offGrid = SPACING_PROPERTY.test(property) && !fillsContainer && !usesGridSpacing(selector, value);
      const broadTransition = property.startsWith('transition') && /\ball\b/.test(value);
      // In addition to the cursor above, Phase 15 acceptance 13 requires the thinking dots
      // until the first token arrives; they fade by opacity and stop under reduced motion.
      const thinkingDots = selector === '.assistant-panel__dot' && /^animation/.test(property);
      return offGrid || broadTransition || (forbiddenPhase9Effect(property, value) && !thinkingDots)
        ? [`${selector} { ${property}: ${value} }`]
        : [];
    }));
    expect(actual).toEqual(expected);
    expect(violations).toEqual([]);
  });

  test('memory quota, character counts and log timestamps use tabular figures', () => {
    for (const [file, selector] of [
      ['MemoryTab', '.assistant-memory__usage-copy'],
      ['MemoryTab', '.assistant-memory__count'],
      ['LogsTab', '.assistant-logs__time'],
      ['LogsTab', '.assistant-logs__count'],
    ]) {
      const rule = phase9CssRules(`components/assistant/${file}.css`).find(({ selector: group }) =>
        group.split(',').some((item) => item.trim() === selector));
      expect(new Map(parseDeclarations(rule?.body ?? '')).get('font-variant-numeric'), selector).toBe('tabular-nums');
    }
  });

  test('assistant surfaces omit decorative emoji, image assets and pulse utilities', () => {
    const files = /(?:AssistantPanel|ModeToggle|MemoryDrawer|MemoryTab|LogsTab|ExportBar|ConfirmCard|AssistantSettings|PersonaSettings)\.tsx$/;
    for (const [path, source] of nonTestSources.filter(([name]) => files.test(name))) {
      expect(source, path).not.toMatch(EMOJI);
      expect(source, path).not.toMatch(/<img\b|\banimate-(?:pulse|ping|bounce)\b/);
    }
  });
});

// ---------------------------------------------------------------------------
// 6. One primary button per stage & status marks have text or icon
// ---------------------------------------------------------------------------

class TestNode {
  childNodes: TestNode[] = [];
  parentNode: TestNode | null = null;
  nodeValue: string | null = null;
  constructor(
    public nodeType: number,
    public nodeName: string,
    public ownerDocument: TestDocument,
  ) {}
  appendChild(node: TestNode) {
    node.parentNode?.removeChild(node);
    this.childNodes.push(node);
    node.parentNode = this;
    return node;
  }
  removeChild(node: TestNode) {
    this.childNodes.splice(this.childNodes.indexOf(node), 1);
    node.parentNode = null;
    return node;
  }
  insertBefore(node: TestNode, before: TestNode) {
    node.parentNode?.removeChild(node);
    this.childNodes.splice(this.childNodes.indexOf(before), 0, node);
    node.parentNode = this;
    return node;
  }
  get firstChild() {
    return this.childNodes[0] ?? null;
  }
  get textContent(): string {
    return this.nodeValue ?? this.childNodes.map((child) => child.textContent).join('');
  }
  set textContent(value: string) {
    this.childNodes = [];
    this.nodeValue = this.nodeType === 3 ? value : null;
    if (this.nodeType !== 3 && value) this.appendChild(this.ownerDocument.createTextNode(value));
  }
  addEventListener() {}
  removeEventListener() {}
}

class TestElement extends TestNode {
  tagName: string;
  namespaceURI = 'http://www.w3.org/1999/xhtml';
  style: Record<string, string> = {};
  attributes: Record<string, string> = {};
  value = '';
  checked = false;
  selected = false;
  disabled = false;
  multiple = false;
  constructor(tag: string, document: TestDocument) {
    super(1, tag.toUpperCase(), document);
    this.tagName = this.nodeName;
  }
  setAttribute(name: string, value: string) {
    this.attributes[name] = String(value);
  }
  removeAttribute(name: string) {
    delete this.attributes[name];
  }
  setAttributeNS(_namespace: string, name: string, value: string) {
    this.setAttribute(name, value);
  }
  get options(): TestElement[] {
    return this.childNodes.flatMap((child) =>
      child instanceof TestElement ? (child.tagName === 'OPTION' ? [child] : child.options) : [],
    );
  }
  focus() {
    this.ownerDocument.activeElement = this;
  }
}

class TestDocument {
  nodeType = 9;
  documentElement = new TestElement('html', this);
  body = new TestElement('body', this);
  activeElement: TestElement | null = this.body;
  createElement(tag: string) {
    return new TestElement(tag, this);
  }
  createElementNS(_namespace: string, tag: string) {
    return this.createElement(tag);
  }
  createTextNode(value: string) {
    const node = new TestNode(3, '#text', this);
    node.nodeValue = value;
    return node;
  }
  addEventListener() {}
  removeEventListener() {}
}

function reactProps(node: TestNode): Record<string, unknown> {
  const key = Object.keys(node).find((name) => name.startsWith('__reactProps$'));
  return key ? (node as unknown as Record<string, Record<string, unknown>>)[key] : {};
}

function findTestNode(
  root: TestNode,
  predicate: (node: TestNode, props: Record<string, unknown>) => boolean,
): TestNode | undefined {
  if (predicate(root, reactProps(root))) return root;
  for (const child of root.childNodes) {
    const found = findTestNode(child, predicate);
    if (found) return found;
  }
  return undefined;
}

function serializeTestNode(node: TestNode): string {
  if (node.nodeType === 3) return node.nodeValue ?? '';
  if (!(node instanceof TestElement)) return node.childNodes.map(serializeTestNode).join('');
  const tag = node.tagName.toLowerCase();
  const attrs = Object.entries(node.attributes)
    .map(([k, v]) => ` ${k}="${String(v).replace(/"/g, '&quot;')}"`)
    .join('');
  return `<${tag}${attrs}>${node.childNodes.map(serializeTestNode).join('')}</${tag}>`;
}

function countPrimaryButtons(html: string): number {
  return (html.match(/data-primary="true"/g) ?? []).length;
}

const LINEUP: RecommendedLineup = {
  ready: true,
  roles: { brainstorm_and_final_gate: 'codex_sub' },
  source: 'cli',
  notes_en: 'OK',
  notes_zh: 'OK zh',
};

function readyBlueprintCard(): BlueprintCard {
  return {
    title: 'Todo app',
    summary: 'A small todo app.',
    deliverables: ['web/index.html'],
    touched_areas: ['web/'],
    verification_plan: ['npm test'],
    readiness_score: 95,
    ready_to_launch: true,
  };
}

function clearChecklist(): ChecklistItem[] {
  return (['what', 'who', 'scope', 'limits', 'done'] as const).map((id) => ({
    id,
    status: 'clear',
    value: `${id} value`,
  }));
}

function readyTurnResult(): BrainstormTurnResult {
  const recommendation: WorkflowRecommendation = {
    mode: 'overnight',
    preset: null,
    size: 'medium',
    lineup: { roles: LINEUP.roles, model_overrides: {}, size: 'medium' },
    reason_code: 'medium_relay',
    explanation_key: 'workflow.medium_relay',
    fallback: false,
    size_changed: null,
    explanation_codes: ['medium_relay'],
    substitutions: [],
    panelists: [],
    panel_blocked: null,
  };
  return {
    reply: 'Ready to launch.',
    rfc_markdown: '# Todo\n\n## Verification & Acceptance Criteria\n- `npm test`\n',
    blueprint: readyBlueprintCard(),
    provider_used: 'codex_sub',
    offline: false,
    guide: { question: '', options: [], checklist: clearChecklist() },
    error: null,
    recommendation,
  };
}

function extractSpanByClass(html: string, classToken: string): string | null {
  const idx = html.indexOf(classToken);
  if (idx === -1) return null;
  const openStart = html.lastIndexOf('<span', idx);
  if (openStart === -1) return null;
  let depth = 0;
  let pos = openStart;
  while (pos < html.length) {
    const nextOpen = html.indexOf('<span', pos);
    const nextClose = html.indexOf('</span>', pos);
    if (nextClose === -1) return null;
    if (nextOpen !== -1 && nextOpen < nextClose) {
      depth += 1;
      pos = nextOpen + 5;
    } else {
      depth -= 1;
      pos = nextClose + 7;
      if (depth === 0) return html.slice(openStart, pos);
    }
  }
  return null;
}

describe('One primary button per stage and accessible status marks', () => {
  let root: Root | undefined;

  afterEach(() => {
    if (root) act(() => root!.unmount());
    root = undefined;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  test('GuidedBrainstormStep shows exactly one data-primary="true" button across initial, ready recommendation and launch confirmation states', async () => {
    const emptyApi: GuidedBrainstormApi = {
      brainstormChat: vi.fn(),
      startRun: vi.fn(async () => ({ run_id: 'run-1' })),
    };

    const initialHtml = renderToStaticMarkup(
      createElement(GuidedBrainstormStep, {
        locale: 'en',
        lineup: LINEUP,
        onLaunched: vi.fn(),
        api: emptyApi,
      }),
    );
    expect(countPrimaryButtons(initialHtml)).toBe(1);

    const document = new TestDocument();
    const storageData = new Map<string, string>();
    vi.stubGlobal('document', document);
    vi.stubGlobal('window', {
      document,
      HTMLIFrameElement: class {},
      matchMedia: () => ({ matches: true }),
      localStorage: {
        getItem: (k: string) => storageData.get(k) ?? null,
        setItem: (k: string, v: string) => void storageData.set(k, v),
        removeItem: (k: string) => void storageData.delete(k),
      },
    });
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);

    const turn = readyTurnResult();
    const session: GuidedSession = {
      schema_version: 1,
      active_stage: 'blueprint',
      workspace_path: '/repo',
      active_run_id: null,
      brainstorm: {
        messages: [
          { role: 'user', content: 'Build a todo app' },
          { role: 'assistant', content: turn.reply },
        ],
        checklist: clearChecklist(),
        latest_rfc_draft: turn.rfc_markdown,
        selected_l0_model: null,
        has_online_draft: true,
        guided_turn_snapshot: JSON.stringify(turn),
      },
      workflow: {
        mode: 'overnight',
        lineup: { roles: LINEUP.roles, model_overrides: {}, size: 'medium' },
        preset: null,
        panel_enabled: false,
        launch_request_id: null,
      },
      open_human_gate: null,
      open_drawer: null,
    };

    const services = {
      getGuidedSession: vi.fn(async () => structuredClone(session)),
      saveGuidedSession: vi.fn(async () => structuredClone(session)),
      resetGuidedSession: vi.fn(async () => structuredClone(session)),
      getL0Models: vi.fn(async () => ({
        models: [{ provider: 'codex_sub', model: 'gpt-6', effort: 'high', spec: 'codex_sub:gpt-6@high', label: 'GPT-6' }],
        auto_selected: 'codex_sub:gpt-6@high',
      })),
      getModelCatalog: vi.fn(async () => ({ ...BUILTIN_MODEL_CATALOG, cache: {} })),
      getLineupProfiles: vi.fn(async () => ({ profiles: [], last_used: null })),
      saveLineupProfile: vi.fn(),
      deleteLineupProfile: vi.fn(),
      saveLastUsedLineup: vi.fn(async () => ({ profiles: [], last_used: null })),
      checkRfc: vi.fn(),
      recommendBlueprint: vi.fn(),
      getRolesConfig: vi.fn(async () => ({ budget_profile: 'balanced' as const })),
      proposeBindings: vi.fn(async () => ({
        status: 'none' as const,
        criteria: [],
        commands: [],
        bindings: [],
        model: null,
        error: null,
      })),
    };

    const container = document.createElement('div');
    root = createRoot(container as unknown as HTMLElement);
    await act(async () => {
      root!.render(
        createElement(GuidedBrainstormStep, {
          locale: 'en',
          lineup: LINEUP,
          onLaunched: vi.fn(),
          api: emptyApi,
          projectPath: '/repo',
          services: services as never,
        }),
      );
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    const launchBtn = findTestNode(
      container,
      (_node, props) => typeof props.className === 'string' && props.className.split(' ').includes('guided-launch-bar__launch'),
    );
    expect(launchBtn).toBeDefined();
    expect(countPrimaryButtons(serializeTestNode(container))).toBe(1);

    await act(async () => {
      (reactProps(launchBtn!).onClick as () => void)();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    const confirmBtn = findTestNode(
      container,
      (_node, props) => typeof props.className === 'string' && props.className.split(' ').includes('guided-launch-bar__confirm-start'),
    );
    expect(confirmBtn).toBeDefined();
    expect(countPrimaryButtons(serializeTestNode(container))).toBe(1);
  });

  test('GuidedSignOffPanel shows exactly one data-primary="true" button when ready for final gate', () => {
    const A = 'a'.repeat(40);
    const B = 'b'.repeat(40);
    const summary: SignOffSummary = {
      testsPassed: 4,
      testsTotal: 4,
      changedFiles: ['src/app.ts'],
      reportUrl: '/api/runs/run-1/report',
    };
    const lineage: SignOffLineage = {
      status: 'READY_FOR_FINAL_GATE',
      lineage: { parent_run_id: null, base_ref: 'main', start_sha: A, result_sha: B },
      rootStartSha: A,
      currentBaseSha: A,
      mergedSha: null,
      preMergeSha: null,
    };
    const props: GuidedSignOffPanelProps = {
      runId: 'run-1',
      runStatus: 'READY_FOR_FINAL_GATE',
      summary,
      lineage,
      locale: 'en',
      onFinalized: vi.fn(),
      finalizer: vi.fn(),
      lineageLoader: vi.fn(async () => lineage),
      priorRfc: '# Spec',
      onRequestRevision: vi.fn(),
    };
    const html = renderToStaticMarkup(createElement(GuidedSignOffPanel, props));
    expect(countPrimaryButtons(html)).toBe(1);
  });

  // A run that is working needs nothing from the user, so its page has no main button; every other state has one.
  test.each([
    ['build', 'RUNNING', 0],
    ['build', 'PAUSED', 1],
    ['build', 'FAILED', 1],
    ['signoff', 'PAUSED', 1],
    ['signoff', 'READY_FOR_FINAL_GATE', 1],
  ] as const)('GuidedWorkbench in %s (%s) shows %i data-primary="true" buttons', async (stage, runStatus, primaries) => {
    vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
    vi.stubGlobal('window', { HTMLIFrameElement: class HTMLIFrameElement {} });

    const stored: GuidedSession = {
      schema_version: 1,
      active_stage: stage,
      workspace_path: '/repo',
      active_run_id: 'r1',
      brainstorm: {
        messages: [],
        checklist: [],
        latest_rfc_draft: '# Spec',
        selected_l0_model: null,
        has_online_draft: true,
      },
      workflow: {
        mode: 'overnight',
        lineup: { roles: { brainstorm_and_final_gate: 'codex_sub' }, model_overrides: {} },
        preset: null,
        panel_enabled: false,
        launch_request_id: null,
        guided_selected_lineup: LINEUP,
      },
      open_human_gate: null,
      open_drawer: null,
    };

    const current: LiveRunSnapshot = {
      run: {
        id: 'r1',
        status: runStatus,
        summary: runStatus === 'FAILED' ? 'Tests failed' : undefined,
      },
      milestones: [{ id: 'M1', title: 'Milestone 1', status: runStatus === 'READY_FOR_FINAL_GATE' ? 'PASSED' : 'RUNNING' }],
      tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Implement', status: runStatus === 'FAILED' ? 'FAILED' : 'PASSED' }],
      events: [],
      quotas: [],
    };

    const recentRuns: RunListItem[] = [
      {
        id: 'r1',
        status: runStatus,
        mode: 'overnight',
        created_at: 1,
        updated_at: 1,
        finished_at: null,
        elapsed_sec: 5,
        passed_tasks: 1,
        total_tasks: 1,
        passed_milestones: 0,
        total_milestones: 1,
      },
    ];

    const client = {
      getGuidedSession: vi.fn(async () => structuredClone(stored)),
      saveGuidedSession: vi.fn(async (patch: GuidedSessionPatch) => ({
        ...stored,
        ...(patch as Partial<GuidedSession>),
      })),
      resetGuidedSession: vi.fn(async () => structuredClone(stored)),
      getWorkspaceInfo: vi.fn(async () => ({ path: '/repo' })),
      getRun: vi.fn(async () => current),
      getLatestRun: vi.fn(async () => current),
      getRelayTimeline: vi.fn(async (id: string) => ({ run_id: id, calls: 0, lanes: [], range: null })),
      getRunHandoffs: vi.fn(async (id: string) => ({ run_id: id, handoffs: [], receipts: [] })),
      getLineageRun: vi.fn(async (id: string) => ({
        run: { id, status: runStatus, parent_run_id: null, base_ref: 'main', start_sha: 'a'.repeat(40), result_sha: 'b'.repeat(40) },
        events: [],
        milestones: [],
        tasks: [],
        quotas: [],
      })),
      getRunEvidence: vi.fn(async (id: string) => ({
        run_id: id,
        rfc_available: true,
        criteria: [],
        run_level_receipts: [],
        summary: { criteria: 0, passed: 0, failed: 0, files_only: 0, not_linked: 0, receipts: 0 },
      })),
      brainstormChat: vi.fn(),
      brainstormConfirm: vi.fn(),
      startRun: vi.fn(),
      resolveRunTask: vi.fn(),
      finalizeRun: vi.fn(),
      rollbackRun: vi.fn(),
    } as unknown as BatonApiClient;

    let view: ReactNode = null;
    const container = { nodeType: 1, tagName: 'DIV', ownerDocument: null, addEventListener() {} };
    root = createRoot(container as unknown as HTMLElement);

    function Probe(props: GuidedWorkbenchProps) {
      view = useGuidedWorkbenchView(props);
      return null;
    }

    await act(async () => {
      root!.render(
        createElement(Probe, {
          locale: 'en',
          client,
          apiMode: 'local',
          liveSnapshot: current,
          onFollowRun: vi.fn(),
          recentRuns,
          syncStatus: 'synced',
          controlsBusy: false,
          onSelectRun: vi.fn(),
          onChangeRun: vi.fn(async () => true),
        }),
      );
    });

    const html = renderToStaticMarkup(view);
    expect(countPrimaryButtons(html), `${stage} (${runStatus}) primary button count`).toBe(primaries);
  });

  test('BatonNode readiness mark always includes an icon or text, and passed state does not render green passed/success badge', () => {
    const baseProps: Omit<NodeProps<BatonFlowNode>, 'data'> = {
      id: 'build',
      type: 'baton',
      dragging: false,
      zIndex: 0,
      selectable: true,
      deletable: true,
      selected: false,
      draggable: true,
      isConnectable: true,
      positionAbsoluteX: 0,
      positionAbsoluteY: 0,
    };

    const readinessCases: Array<readonly [ReadinessState, ProviderHealth]> = [
      ['ready', { provider: 'codex_sub', ok: true, detail: 'Ready' }],
      ['cooldown', { provider: 'codex_sub', ok: true, detail: 'Cooling down', cooldown_until: Date.now() + 60_000 }],
      ['missing', { provider: 'codex_sub', ok: false, detail: 'Missing' }],
    ];

    const states = ['idle', 'active', 'retrying', 'escalated', 'passed', 'failed'] as const;

    for (const state of states) {
      for (const [readiness, health] of readinessCases) {
        const node = createElement(BatonNode, {
          ...baseProps,
          data: {
            nodeType: 'worker_node',
            label: 'Build',
            provider: health.provider,
            state,
            providerHealth: new Map([[health.provider, health]]),
            readinessTime: Date.now(),
          },
        });
        const markup = renderToStaticMarkup(createElement(ReactFlowProvider, null, node));
        const readinessSpan = extractSpanByClass(markup, `baton-node__readiness--${readiness}`);
        expect(readinessSpan, `missing .baton-node__readiness--${readiness} for state=${state}`).not.toBeNull();
        const inner = readinessSpan!.replace(/^<span[^>]*>/, '').replace(/<\/span>$/, '');
        const hasSvg = /<svg\b/i.test(inner);
        const visibleText = inner.replace(/<[^>]+>/g, '').trim();
        expect(
          hasSvg || visibleText.length > 0,
          `state=${state}, readiness=${readiness}: .baton-node__readiness must contain <svg or text, got "${readinessSpan}"`,
        ).toBe(true);
      }
    }

    const passedMarkup = renderToStaticMarkup(
      createElement(
        ReactFlowProvider,
        null,
        createElement(BatonNode, {
          ...baseProps,
          data: {
            nodeType: 'worker_node',
            label: 'Build',
            provider: 'codex_sub',
            state: 'passed',
            providerHealth: new Map([['codex_sub', { provider: 'codex_sub', ok: false, detail: 'Missing' }]]),
            readinessTime: Date.now(),
          },
        }),
      ),
    );
    const passedBadgeLabel = MESSAGES.en.nodeStates.passed;
    const passedBadgeMatch = new RegExp(`<span[^>]*>${passedBadgeLabel}</span>`).exec(passedMarkup);
    expect(passedBadgeMatch, 'expected passed state badge in markup').not.toBeNull();
    expect(passedMarkup).not.toMatch(/status-passed|emerald|variant="(?:passed|success)"/i);
  });
});
