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

  test('mounts the time machine as the only rollback selector in sign-off', () => {
    expect(signOff).toContain('<LineageTimeMachine');
    for (const mode of ['revert_revision', 'abandon_all', 'undo']) {
      expect(signOff).not.toMatch(new RegExp(`onClick=\\{[^}]*openRollback(?:Confirmation)?\\(['"]${mode}['"]`));
    }
  });
});
