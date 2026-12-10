import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import type { NodeProps } from '@xyflow/react';
import { I18nProvider } from '../../i18n';
import { BatonNode, type BatonFlowNode, type BatonNodeData } from './BatonNode';

vi.mock('@xyflow/react', () => ({
  Handle: () => null,
  Position: { Left: 'left', Right: 'right' },
}));

function renderNode(data: Partial<BatonNodeData>): string {
  const props = {
    id: 'live-task-T1',
    type: 'baton',
    data: {
      label: 'T1 · Build UI',
      nodeType: 'worker_node',
      state: 'idle',
      showReadiness: false,
      ...data,
    } as BatonNodeData,
    selected: false,
    isConnectable: false,
    dragging: false,
    zIndex: 0,
    positionAbsoluteX: 0,
    positionAbsoluteY: 0,
  } as unknown as NodeProps<BatonFlowNode>;
  return renderToStaticMarkup(createElement(I18nProvider, null, createElement(BatonNode, props)));
}

describe('BatonNode domain badge', () => {
  test('renders localized domain badge with and without a model, and omits it when no domain is set', () => {
    const withoutModel = renderNode({ domain: 'frontend' });
    expect(withoutModel).toContain('data-task-domain="frontend"');
    expect(withoutModel).toContain('>Frontend<');

    const withModel = renderNode({ domain: 'copy', provider: 'agy_sub', model: 'gemini-4-neon@medium' });
    expect(withModel).toContain('data-task-domain="copy"');
    expect(withModel).toContain('>Writing<');
    expect(withModel).toContain('gemini-4-neon@medium');

    const noDomain = renderNode({ provider: 'codex_sub', model: 'gpt-6.2-sol@high' });
    expect(noDomain).not.toContain('data-task-domain=');
  });
});
