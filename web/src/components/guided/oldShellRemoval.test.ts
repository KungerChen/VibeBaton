import { describe, expect, test } from 'vitest';

const sources = import.meta.glob<string>('../../**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true });
const signOff = sources['./GuidedSignOffPanel.tsx'];

describe('workbench shell removal (AC 13)', () => {
  test('removes the retired modules and their tests', () => {
    const paths = Object.keys(sources);
    expect(paths).toContain('../../lib/hashRoute.ts');
    expect(paths).toContain('../inspector/BattleReportModal.tsx');
    expect(paths).toContain('../HeaderBar.tsx');
    for (const path of [
      '../../lib/studioMode.ts', '../../lib/studioMode.test.ts',
      '../inspector/LiveRunPanel.tsx', '../inspector/LiveRunPanel.test.ts',
      '../AttentionBanner.tsx', '../AttentionBanner.test.ts',
    ]) {
      expect(paths).not.toContain(path);
    }
  });

  test('keeps retired identifiers out of production sources', () => {
    const production = Object.entries(sources).filter(([path]) => !/\.test\.tsx?$/.test(path));
    for (const name of ['studioMode', 'liveViewActive', 'LiveRunPanel', 'AttentionBanner', 'rollbackUi']) {
      expect(production.filter(([, source]) => source.includes(name)).map(([path]) => path), name).toEqual([]);
    }
  });

  test('loads the sign-off page and the diagnosis dialog on demand only', () => {
    const base = 'http://src/components/guided/';
    const files = new Map(Object.entries(sources).map(([path, source]) => [new URL(path, base).href, source]));
    const entry = new URL('../../App.tsx', base).href;
    const reached = new Set([entry]);
    for (const file of reached) {
      // Dynamic `import()` and type-only statements add nothing to the first bundle.
      for (const [, typeOnly, target] of files.get(file)!.matchAll(/^(?:import|export)\s(type\s)?(?:[^;'"]*?\sfrom\s)?['"](\.[^'"]+)['"]/gm)) {
        if (typeOnly) continue;
        const url = new URL(target, file).href;
        const found = [url, `${url}.ts`, `${url}.tsx`, `${url}/index.ts`, `${url}/index.tsx`].find((path) => files.has(path));
        if (found) reached.add(found);
      }
    }
    const names = [...reached].map((path) => path.split('/').at(-1));
    expect(names).toEqual(expect.arrayContaining(['GuidedWorkbench.tsx', 'FailureDiagnosisSummary.tsx', 'signOffLineage.ts']));
    for (const name of ['GuidedSignOffPanel.tsx', 'SignOffEvidence.tsx', 'SignoffDiffViewer.tsx', 'EvidenceMatrix.tsx', 'LineageTimeMachine.tsx',
      'FailureDiagnosisDialog.tsx']) expect(names).not.toContain(name);
  });

  test('mounts the time machine as the only rollback selector in sign-off', () => {
    expect(signOff).toContain('<LineageTimeMachine');
    for (const mode of ['revert_revision', 'abandon_all', 'undo']) {
      expect(signOff).not.toMatch(new RegExp(`onClick=\\{[^}]*openRollback(?:Confirmation)?\\(['"]${mode}['"]`));
    }
  });
});
