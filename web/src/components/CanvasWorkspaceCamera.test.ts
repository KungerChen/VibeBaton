import { act, createElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, assert, beforeEach, describe, expect, test, vi } from 'vitest';
import type { Rect, Viewport } from '@xyflow/react';
import { collectElements, stubTestDom, type TestElement } from '../testSupport/reactDom';
import { CanvasCamera, FOCUS_MIN_ZOOM, focusViewport, minimapSize, type CanvasFocus } from './CanvasWorkspaceCamera';

const NODE = { width: 272, height: 200 };
const boxes: Record<string, Rect> = {
  a: { x: 0, y: 0, ...NODE }, b: { x: 300, y: 0, ...NODE }, far: { x: 3000, y: 0, ...NODE },
};
const size = { width: 840, height: 770 };
let ready = true;
let viewport: Viewport = { x: 0, y: 0, zoom: 1 };
const setViewport = vi.fn((next: Viewport, _options?: { duration: number }) => { viewport = next; return Promise.resolve(true); });
const flow = {
  getInternalNode: (id: string) => boxes[id] && { measured: NODE, internals: { positionAbsolute: boxes[id] } },
  getViewport: () => viewport,
  setViewport,
};

vi.mock('@xyflow/react', async (load) => ({
  ...await load<typeof import('@xyflow/react')>(),
  useReactFlow: () => flow,
  useNodesInitialized: () => ready,
  useStore: (select: (state: typeof size) => unknown) => select(size),
  ControlButton: (props: Record<string, unknown>) => createElement('button', props),
}));
vi.mock('../lib/motion', () => ({ deviceReducesMotion: () => false }));

const place = (box: Rect, view: Viewport) => ({
  left: box.x * view.zoom + view.x, right: (box.x + box.width) * view.zoom + view.x,
  top: box.y * view.zoom + view.y, bottom: (box.y + box.height) * view.zoom + view.y,
});

describe('focusViewport', () => {
  test('centres the nodes at full size when they fit', () => {
    expect(focusViewport([boxes.a], 840, 770)).toEqual({ x: 284, y: 285, zoom: 1 });
  });

  test('never goes below the readable zoom: nodes too far apart leave only the first one in view', () => {
    const view = focusViewport([boxes.a, boxes.far], 840, 770);
    expect(view).toEqual(focusViewport([boxes.a], 840, 770));
    expect(focusViewport([{ x: 0, y: 0, width: 4000, height: 200 }], 840, 770).zoom).toBe(FOCUS_MIN_ZOOM);
    expect(FOCUS_MIN_ZOOM).toBeGreaterThanOrEqual(0.6);
  });

  test.each([[840, 770], [784, 352], [660, 352], [660, 300]])('keeps the first node clear of the minimap on a %i×%i canvas', (width, height) => {
    const view = focusViewport([boxes.a, boxes.b], width, height);
    const map = minimapSize(width);
    const { right, bottom } = place(boxes.a, view);
    expect(right <= width - map.width || bottom <= height - map.height).toBe(true);
  });
});

describe('CanvasCamera', () => {
  let container: TestElement;
  let root: Root;
  const held = { current: false };

  beforeEach(() => {
    const mounted = stubTestDom(createRoot, { stubGlobal: vi.stubGlobal });
    container = mounted.container;
    root = mounted.root as unknown as Root;
    Object.assign(size, { width: 840, height: 770 });
    ready = true;
    held.current = false;
    viewport = { x: 0, y: 0, zoom: 1 };
    setViewport.mockClear();
  });
  afterEach(() => {
    act(() => root.unmount());
    vi.unstubAllGlobals();
  });

  const show = (focus: Partial<CanvasFocus>) => act(() => root.render(
    createElement(CanvasCamera, { focus: { nodeIds: ['a'], locateLabel: 'Locate', ...focus }, held })));
  const at = (id: string) => focusViewport([boxes[id]], size.width, size.height);

  test('opens on the focus node, returns to it after a resize and follows the run to the next one', () => {
    ready = false;
    show({});
    expect(setViewport).not.toHaveBeenCalled();
    ready = true;
    show({});
    expect(setViewport).toHaveBeenLastCalledWith(at('a'), undefined);

    size.height = 490;
    show({});
    expect(setViewport).toHaveBeenLastCalledWith(at('a'), undefined);

    const calls = setViewport.mock.calls.length;
    show({ nodeIds: ['a'] });
    expect(setViewport).toHaveBeenCalledTimes(calls);

    show({ nodeIds: ['far'] });
    expect(setViewport).toHaveBeenLastCalledWith(at('far'), { duration: 300 });
  });

  test('stays put once the user has moved the map, until they ask for the current step', () => {
    show({});
    held.current = true;
    setViewport.mockClear();
    size.height = 490;
    show({});
    show({ nodeIds: ['far'] });
    expect(setViewport).not.toHaveBeenCalled();

    const [locate] = collectElements(container, (el) => el.tagName === 'BUTTON');
    assert(locate);
    expect(locate.getAttribute('aria-label')).toBe('Locate');
    act(() => { locate.dispatchEvent(new Event('click', { bubbles: true })); });
    expect(setViewport).toHaveBeenLastCalledWith(at('far'), { duration: 300 });
    expect(held.current).toBe(false);
  });

  test('does not follow the run while a node is selected, and brings a selected node into view only when it is outside', () => {
    show({});
    setViewport.mockClear();
    show({ selectedIds: ['a'] });
    show({ selectedIds: ['a'], nodeIds: ['far'] });
    // Re-applying the same focus is harmless; going to the new step would not be.
    expect(setViewport.mock.calls.every(([view]) => view.x === at('a').x)).toBe(true);

    show({ selectedIds: ['far'] });
    expect(setViewport).toHaveBeenLastCalledWith(at('far'), { duration: 300 });
    show({});
    expect(setViewport).toHaveBeenLastCalledWith(at('a'), { duration: 300 });
  });

  test('re-selecting a node after deselecting and panning it off-screen brings it back into view', () => {
    show({ selectedIds: ['a'] });
    show({ selectedIds: [] });
    held.current = true;
    viewport = { x: -5000, y: 0, zoom: 1 };
    setViewport.mockClear();

    show({ selectedIds: ['a'] });
    expect(setViewport).toHaveBeenLastCalledWith(at('a'), { duration: 300 });
  });
});
