import { Position, type EdgeProps } from '@xyflow/react';
import { createElement } from 'react';
import { afterEach, describe, expect, test, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { collectElements, mount, propsOf, unmountAll } from '../../testSupport/reactDom';
import { BatonEdge, EDGE_TONE_COLORS, edgeSemanticTone, type EdgeVisualState } from './BatonEdge';

const { readFileSync } = await vi.importActual<{ readFileSync(path: URL, encoding: 'utf8'): string }>('node:fs');

afterEach(() => {
  unmountAll();
  vi.unstubAllGlobals();
});

async function renderEdge(data: { active?: boolean; traversed?: boolean; visualState?: EdgeVisualState }, motion = 'full') {
  const props = {
    id: 'e1', source: 'a', target: 'b', sourceX: 0, sourceY: 0, targetX: 100, targetY: 50,
    sourcePosition: Position.Right, targetPosition: Position.Left, data,
    style: { strokeDasharray: '6 5' },
  } as EdgeProps;
  const { container } = await mount(createElement(I18nProvider, null, createElement(BatonEdge, props)), {
    setup: ({ doc }) => { doc.documentElement.dataset.motion = motion; },
  });
  const path = collectElements(container, (el) => el.className.includes('react-flow__edge-path'))[0];
  return {
    particles: collectElements(container, (el) => el.tagName === 'ANIMATEMOTION').length,
    style: propsOf(path).style as Record<string, unknown>,
  };
}

describe('BatonEdge visual states', () => {
  test('animates a flowing edge only when motion is allowed', async () => {
    const flowing = { active: true, visualState: 'flowing' } as const;
    expect((await renderEdge(flowing)).particles).toBe(2);
    const reduced = await renderEdge(flowing, 'reduced');
    expect(reduced.particles).toBe(0);
    expect(reduced.style).toMatchObject({ stroke: EDGE_TONE_COLORS.normal.active, strokeWidth: 3 });
  });

  test.each([
    ['active', EDGE_TONE_COLORS.normal.active, '6 5'],
    [undefined, EDGE_TONE_COLORS.normal.active, '6 5'],
    ['paused', 'var(--border-strong)', '8 5'],
    ['failed', 'var(--status-failed)', 'none'],
    ['static', EDGE_TONE_COLORS.normal.traversed, '6 5'],
  ] as const)('draws %s without particles', async (visualState, stroke, strokeDasharray) => {
    const { particles, style } = await renderEdge({ active: true, traversed: true, visualState });
    expect(particles).toBe(0);
    expect(style).toMatchObject({ stroke, strokeDasharray });
  });

  test('never uses the waiting colour', () => {
    for (const file of ['BatonEdge.tsx', 'BatonEdge.css']) {
      expect(readFileSync(new URL(file, import.meta.url), 'utf8')).not.toMatch(/--warning|--status-waiting/);
    }
  });
});

describe('edgeSemanticTone', () => {
  test.each([
    ['pass', 'normal'],
    ['approve', 'normal'],
    ['out', 'normal'],
    ['dag', 'normal'],
    ['rfc', 'normal'],
    ['critical', 'normal'],
    ['routine', 'normal'],
    [undefined, 'normal'],
    [null, 'normal'],
    ['fail', 'retry'],
    ['minor_fix', 'retry'],
    ['reject', 'retry'],
    ['escalate', 'escalate'],
  ] as const)('maps handle %s to %s', (handle, expected) => {
    expect(edgeSemanticTone(handle)).toBe(expected);
  });

  test('defines distinct colors for normal, retry, and escalate tones', () => {
    const activeColors = new Set([
      EDGE_TONE_COLORS.normal.active,
      EDGE_TONE_COLORS.retry.active,
      EDGE_TONE_COLORS.escalate.active,
    ]);
    const traversedColors = new Set([
      EDGE_TONE_COLORS.normal.traversed,
      EDGE_TONE_COLORS.retry.traversed,
      EDGE_TONE_COLORS.escalate.traversed,
    ]);

    expect(activeColors.size).toBe(3);
    expect(traversedColors.size).toBe(3);
  });
});
