import { act, createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import { BatonApiClient } from '../api/client';
import { starter_2tier } from '../data/presets';
import { I18nProvider } from '../i18n';
import { MESSAGES } from '../i18n/messages';
import { mount, unmountAll } from '../testSupport/reactDom';
import { RightInspector } from './RightInspector';

describe('RightInspector guidance and auto-tab switching', () => {
  test('renders the empty-state helper hint in GraphDetails without a trace shortcut button', () => {
    const markup = renderToStaticMarkup(createElement(RightInspector, {
      mode: 'local',
      client: new BatonApiClient(),
      graph: starter_2tier,
      selectedNodeId: null,
      selectedEdgeId: null,
      onUpdateNode: vi.fn(),
      onUpdateEdge: vi.fn(),
      trace: [],
      stepIndex: 0,
      onJumpToStep: vi.fn(),
      onToast: vi.fn(),
    }));

    expect(markup).toContain(MESSAGES.en.inspector.emptyHint);
    expect(markup).not.toContain('Open trace');
    expect(markup).not.toContain('live run');
    expect(markup).not.toContain(MESSAGES.en.inspector.startRealRun);
  });

  test('auto-switches back to Inspector tab when a node is selected while viewing Trace', async () => {
    const client = new BatonApiClient();
    const baseProps = {
      mode: 'demo' as const,
      client,
      graph: starter_2tier,
      selectedEdgeId: null,
      onUpdateNode: vi.fn(),
      onUpdateEdge: vi.fn(),
      trace: [],
      stepIndex: 0,
      onJumpToStep: vi.fn(),
      onToast: vi.fn(),
    };

    try {
      const { container, render } = await mount(createElement(I18nProvider, {
        children: createElement(RightInspector, { ...baseProps, selectedNodeId: null }),
      }));

      const traceTab = container.find('button', (el) => el.getAttribute('role') === 'tab' && el.textContent.includes(MESSAGES.en.inspector.tabTrace));
      expect(traceTab).toBeDefined();
      await act(async () => { traceTab!.dispatchEvent(new Event('click', { bubbles: true })); });
      expect(String(traceTab!.getAttribute('aria-selected'))).toBe('true');

      // Selecting a node (e.g. Quick start Step 3) must auto-switch back to Inspector.
      await render(createElement(I18nProvider, {
        children: createElement(RightInspector, { ...baseProps, selectedNodeId: starter_2tier.nodes[0].id }),
      }));

      const inspectorTab = container.find('button', (el) => el.getAttribute('role') === 'tab' && el.textContent.includes('Inspector'));
      expect(String(inspectorTab?.getAttribute('aria-selected'))).toBe('true');
      expect(String(traceTab?.getAttribute('aria-selected'))).toBe('false');
    } finally {
      unmountAll();
      vi.unstubAllGlobals();
    }
  });
});
