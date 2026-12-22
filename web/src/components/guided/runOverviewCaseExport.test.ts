import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, assert, describe, expect, test, vi } from 'vitest';
import { buildLiveRunGraph } from '../../engine/liveRunGraph';
import { MESSAGES } from '../../i18n/messages';
import { mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import type { LiveRunSnapshot } from '../../types/graph';
import { RunOverviewPanel } from './ContextDrawer';
import contextDrawerSource from './ContextDrawer.tsx?raw';

const RUN_ID = 'run-20261129-xyz789';

const snapshot: LiveRunSnapshot = {
  run: { id: RUN_ID, status: 'RUNNING' },
  milestones: [{ id: 'M1', title: 'Core', status: 'RUNNING' }],
  tasks: [{ id: 'T1', milestone_id: 'M1', title: 'Implement feature', status: 'RUNNING', tier: 'critical' }],
  events: [{ id: 1, kind: 'run_created', message: 'Created', created_at: 100 }],
  quotas: [],
};

describe('RunOverviewPanel case export action', () => {
  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
  });

  test('renders export anonymized case button when onExportCase is provided and invokes it with runId', async () => {
    const view = buildLiveRunGraph(snapshot, 'en');
    const onExportCase = vi.fn();
    const label = MESSAGES.en.guided.relay.overview.exportCase;

    const markup = renderToStaticMarkup(createElement(RunOverviewPanel, {
      snapshot,
      view,
      locale: 'en',
      onExportCase,
    }));
    expect(markup).toContain(label);

    const { container } = await mount(createElement(RunOverviewPanel, { snapshot, view, locale: 'en', onExportCase }));
    const button = container.find('button', (node) => node.textContent.trim() === label);
    assert(button, `Expected button "${label}"`);
    const onClick = propsOf(button).onClick as (() => void) | undefined;
    assert(onClick, 'Expected onClick handler on export case button');

    await act(async () => {
      onClick();
    });
    expect(onExportCase).toHaveBeenCalledExactlyOnceWith(RUN_ID);
  });

  test('does not render export button when onExportCase is omitted', () => {
    const view = buildLiveRunGraph(snapshot, 'en');
    const markup = renderToStaticMarkup(createElement(RunOverviewPanel, {
      snapshot,
      view,
      locale: 'en',
    }));
    expect(markup).not.toContain(MESSAGES.en.guided.relay.overview.exportCase);
  });

  test('ContextDrawer.tsx does not reference messages.transfer.liveRun.shareCase', () => {
    expect(contextDrawerSource).not.toContain('messages.transfer.liveRun.shareCase');
  });
});
