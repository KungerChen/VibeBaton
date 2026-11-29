import { describe, expect, test } from 'vitest';
import { LabHost } from './LabHost';

const rawModules = import.meta.glob<string>(['../../**/*.ts', '../../**/*.tsx'], {
  query: '?raw',
  import: 'default',
  eager: true,
});

function toSrcPath(globKey: string): string {
  const parts = ['components', 'lab'];
  for (const seg of globKey.split('/')) {
    if (seg === '.' || seg === '') continue;
    if (seg === '..') parts.pop();
    else parts.push(seg);
  }
  return parts.join('/');
}

const files = new Map<string, string>(
  Object.entries(rawModules)
    .map(([key, content]) => [toSrcPath(key), content] as const)
    .filter(([path]) => !path.endsWith('.test.ts') && !path.endsWith('.test.tsx')),
);

function resolveModule(fromFile: string, specifier: string): string | null {
  if (!specifier.startsWith('./') && !specifier.startsWith('../')) return null;
  const parts = fromFile.split('/');
  parts.pop();
  for (const segment of specifier.split('/')) {
    if (segment === '.' || segment === '') continue;
    if (segment === '..') {
      parts.pop();
    } else {
      parts.push(segment);
    }
  }
  const base = parts.join('/');
  const candidates = [base, `${base}.ts`, `${base}.tsx`, `${base}/index.ts`, `${base}/index.tsx`];
  return candidates.find((candidate) => files.has(candidate)) ?? null;
}

function isTypeOnlyNamedList(namedBody: string): boolean {
  const items = namedBody
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean);
  return items.length > 0 && items.every((item) => /^type\s+/.test(item));
}

function extractRuntimeImports(source: string): string[] {
  const specifiers: string[] = [];

  // Match static `import ... from '...'` and `export ... from '...'` statements.
  const fromPattern = /^[ \t]*(import|export)[ \t]+([^;'"`]+?)[ \t]+from[ \t]*['"]([^'"]+)['"]/gm;
  for (const match of source.matchAll(fromPattern)) {
    const clause = match[2].trim();
    const spec = match[3];
    if (/^type(?:\s|\{)/.test(clause)) continue;
    if (clause.startsWith('{') && clause.endsWith('}') && isTypeOnlyNamedList(clause.slice(1, -1))) {
      continue;
    }
    specifiers.push(spec);
  }

  // Match side-effect `import '...'`.
  const sideEffectPattern = /^[ \t]*import[ \t]*['"]([^'"]+)['"]/gm;
  for (const match of source.matchAll(sideEffectPattern)) {
    specifiers.push(match[1]);
  }

  // Match dynamic `import('...')`.
  const dynamicPattern = /\bimport\s*\(\s*['"]([^'"]+)['"]\s*\)/g;
  for (const match of source.matchAll(dynamicPattern)) {
    specifiers.push(match[1]);
  }

  return specifiers;
}

function walkRuntimeClosure(entryFile: string): Set<string> {
  const visited = new Set<string>();
  const queue = [entryFile];
  while (queue.length > 0) {
    const current = queue.shift()!;
    if (visited.has(current)) continue;
    visited.add(current);
    const source = files.get(current);
    if (!source) continue;
    for (const specifier of extractRuntimeImports(source)) {
      const target = resolveModule(current, specifier);
      if (target && !visited.has(target)) {
        queue.push(target);
      }
    }
  }
  return visited;
}

function extractJsxTagBlock(source: string, tagName: string): string {
  const openToken = `<${tagName}`;
  const start = source.indexOf(openToken);
  if (start === -1) return '';

  let braceDepth = 0;
  let quote: '"' | "'" | '`' | null = null;
  let escaped = false;

  for (let i = start + openToken.length; i < source.length; i += 1) {
    const ch = source[i];
    if (quote) {
      if (escaped) {
        escaped = false;
      } else if (ch === '\\') {
        escaped = true;
      } else if (ch === quote) {
        quote = null;
      }
      continue;
    }
    if (ch === '"' || ch === "'" || ch === '`') {
      quote = ch;
      continue;
    }
    if (ch === '{') {
      braceDepth += 1;
      continue;
    }
    if (ch === '}') {
      braceDepth = Math.max(0, braceDepth - 1);
      continue;
    }
    if (braceDepth === 0) {
      if (ch === '/' && source[i + 1] === '>') {
        return source.slice(start, i + 2);
      }
      if (ch === '>') {
        const closeTag = `</${tagName}>`;
        const closeIndex = source.indexOf(closeTag, i + 1);
        return closeIndex === -1 ? source.slice(start, i + 1) : source.slice(start, closeIndex + closeTag.length);
      }
    }
  }
  return '';
}

const ALLOWED_LAB_CLIENT_METHODS = new Set([
  'listPresets',
  'getPreset',
  'validate',
  'simulate',
  'getRoles',
  'doctorRole',
]);

const FORBIDDEN_LAB_METHODS = [
  'updateRole',
  'setBudgetProfile',
  'exportRunCase',
  'startRun',
  'controlRun',
  'finalizeRun',
  'rollbackRun',
  'saveGuidedSession',
];

describe('Lab static isolation & read-only client boundary', () => {
  test('LabHost runtime closure excludes runStore, LiveRunPanel, studioMode, ExportCaseModal, and guided/*', () => {
    expect(LabHost).toBeDefined();
    expect(files.has('components/lab/LabHost.tsx')).toBe(true);

    const closure = walkRuntimeClosure('components/lab/LabHost.tsx');

    expect(closure.has('state/runStore.ts')).toBe(false);
    expect(closure.has('components/inspector/LiveRunPanel.tsx')).toBe(false);
    expect(closure.has('lib/studioMode.ts')).toBe(false);
    expect(closure.has('components/transfer/ExportCaseModal.tsx')).toBe(false);
    expect([...closure].filter((path) => path.startsWith('components/guided/'))).toEqual([]);
  });

  test('LabHost runtime closure only calls read-only LabClient methods and contains zero write/run methods', () => {
    const closure = walkRuntimeClosure('components/lab/LabHost.tsx');
    expect(closure.size).toBeGreaterThan(0);

    for (const path of closure) {
      if (path === 'api/client.ts') continue;
      const source = files.get(path)!;

      for (const match of source.matchAll(/\bclient\??\.([A-Za-z_$][\w$]*)\s*\(/g)) {
        const method = match[1];
        expect(
          ALLOWED_LAB_CLIENT_METHODS.has(method),
          `Unexpected client.${method}() call in ${path}`,
        ).toBe(true);
      }

      for (const forbidden of FORBIDDEN_LAB_METHODS) {
        const pattern = path === 'i18n/messages.ts'
          ? new RegExp(`(?:\\.|\\?\\.)\\s*${forbidden}\\s*\\(`)
          : new RegExp(`\\b${forbidden}\\b`);
        expect(
          source,
          `Forbidden method "${forbidden}" found in Lab closure file ${path}`,
        ).not.toMatch(pattern);
      }
    }
  });

  test('App.tsx <LabHost /> prop boundary excludes live run store props and sidebar/editor drop config writes', () => {
    const appSource = files.get('App.tsx');
    expect(appSource).toBeTruthy();

    const labHostBlock = extractJsxTagBlock(appSource!, 'LabHost');
    expect(labHostBlock).toBeTruthy();
    for (const forbiddenProp of ['runStore', 'liveSnapshot', 'recentRuns', 'selectedRunId', 'changeRun']) {
      expect(labHostBlock).not.toMatch(new RegExp(`\\b${forbiddenProp}\\b`));
    }

    const leftSidebarSource = files.get('components/LeftSidebar.tsx');
    const graphEditorSource = files.get('components/inspector/GraphEditor.tsx');
    expect(leftSidebarSource).toBeTruthy();
    expect(graphEditorSource).toBeTruthy();

    expect(leftSidebarSource).not.toMatch(/\bsetBudgetProfile\b/);
    expect(leftSidebarSource).not.toMatch(/\bupdateRole\b/);
    expect(graphEditorSource).not.toMatch(/\bsetBudgetProfile\b/);
    expect(graphEditorSource).not.toMatch(/\bupdateRole\b/);
  });
});
