import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test } from 'vitest';
import { BoundaryCard } from './BoundaryCard';
import { NavigateLink, runRouteHint } from './NavigateLink';
import type { BoundaryView } from './types';

const projectA = { path: 'D:/work/project-a', generation: 3 };
const projectB = { path: 'D:/work/project-b', generation: 4 };
const runRoute = { view: 'run', runId: 'run-1', stage: 'build' } as const;
const settingsRoute = { view: 'settings', section: 'providers' } as const;

describe('links from an earlier answer keep their source project', () => {
  test('a run link only opens in the project that answered', () => {
    expect(runRouteHint(runRoute, projectA, projectA, 'en')).toBeNull();
    expect(runRouteHint(runRoute, projectA, projectB, 'en')).toBe(`Switch back to ${projectA.path} to open this run.`);
    expect(runRouteHint(runRoute, projectA, null, 'en')).toBe(`From project ${projectA.path}`);
    expect(runRouteHint(settingsRoute, null, null, 'en')).toBeNull();
    expect(runRouteHint(runRoute, null, projectB, 'en')).toBe('The source project for this run is unavailable.');
  });

  test('A -> B -> A: the link turns into a hint and comes back', () => {
    const render = (current: typeof projectA) => renderToStaticMarkup(createElement(NavigateLink, {
      route: runRoute, label: 'Build', locale: 'en', sourceWorkspace: projectA, verifiedWorkspace: current,
    }));
    expect(render(projectA)).toContain('href="#/run/run-1/build?workspace=D%3A%2Fwork%2Fproject-a"');
    const inB = render(projectB);
    expect(inB).not.toContain('href=');
    expect(inB).toContain(projectA.path);
    expect(render({ ...projectA, generation: 5 })).toContain('href="#/run/run-1/build?workspace=D%3A%2Fwork%2Fproject-a"');
  });

  test('a boundary card entry to a run follows the same rule', () => {
    const boundary: BoundaryView = {
      code: 'BOUNDARY_FINAL_MERGE', title: 'Final merge needs sign-off', reason: 'Main is protected.',
      alternative: 'Approve it in Sign-Off.', entryRoute: { view: 'run', runId: 'run-1', stage: 'signoff' },
    };
    const render = (current: typeof projectA) => renderToStaticMarkup(createElement(BoundaryCard, {
      boundary, locale: 'zh', sourceWorkspace: projectA, verifiedWorkspace: current,
    }));
    expect(render(projectA)).toContain('href="#/run/run-1/signoff?workspace=D%3A%2Fwork%2Fproject-a"');
    expect(render(projectB)).not.toContain('href=');
    expect(render(projectB)).toContain('切回项目');
  });
});
