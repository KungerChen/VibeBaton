import { describe, expect, test } from 'vitest';
import { leftRunLink, runToReloadAfterLink } from './runLinkReload';

describe('run store rebuilt after leaving a run link', () => {
  test('loads the run the route shows only when a link was just left', () => {
    const link = { runId: 'R1' };
    // R1 opened from an assistant link, then R2 (not the latest) picked from run history.
    expect(leftRunLink(link, null)).toBe(true);
    expect(runToReloadAfterLink(leftRunLink(link, null), 'R2')).toBe('R2');
    // Ordinary rebuilds keep following the latest run.
    expect(leftRunLink(null, null)).toBe(false);
    expect(leftRunLink(null, link)).toBe(false);
    expect(runToReloadAfterLink(false, 'R2')).toBeNull();
    expect(runToReloadAfterLink(true, null)).toBeNull();
  });
});
