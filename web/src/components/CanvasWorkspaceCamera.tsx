import { useCallback, useLayoutEffect, useRef, type RefObject } from 'react';
import { ControlButton, useNodesInitialized, useReactFlow, useStore, type Rect, type Viewport } from '@xyflow/react';
import { LocateFixed } from 'lucide-react';
import { deviceReducesMotion } from '../lib/motion';

/** 低于这个倍率节点上的字就读不清了；全貌交给小地图和「适应画面」。 */
export const FOCUS_MIN_ZOOM = 0.75;
const EDGE_GAP = 24;

export interface CanvasFocus {
  /** 首屏和运行推进时要看清的节点，最重要的在前。 */
  nodeIds: readonly string[];
  /** 用户选中的节点，或选中连线的两端；选中期间不跟随运行，只有它们都在画面外时才移过去。 */
  selectedIds?: readonly string[];
  locateLabel: string;
}

/** 小地图占用的右下角区域；画布窄时缩小。 */
export function minimapSize(canvasWidth: number): { width: number; height: number } {
  return canvasWidth < 800 ? { width: 132, height: 64 } : { width: 200, height: 100 };
}

/** 让这些节点居中且可读的视口，并避开右下角的小地图；放不下或避不开时只保第一个节点。 */
export function focusViewport(boxes: readonly Rect[], width: number, height: number): Viewport {
  const left = Math.min(...boxes.map((box) => box.x));
  const top = Math.min(...boxes.map((box) => box.y));
  const right = Math.max(...boxes.map((box) => box.x + box.width));
  const bottom = Math.max(...boxes.map((box) => box.y + box.height));
  const fit = Math.min(1, (width - 2 * EDGE_GAP) / (right - left), (height - 2 * EDGE_GAP) / (bottom - top));
  if (fit < FOCUS_MIN_ZOOM && boxes.length > 1) return focusViewport(boxes.slice(0, 1), width, height);
  const zoom = Math.max(fit, FOCUS_MIN_ZOOM);
  let x = width / 2 - ((left + right) / 2) * zoom;
  let y = height / 2 - ((top + bottom) / 2) * zoom;
  const map = minimapSize(width);
  const overX = right * zoom + x - (width - map.width - EDGE_GAP);
  const overY = bottom * zoom + y - (height - map.height - EDGE_GAP);
  if (overX > 0 && overY > 0) {
    if (top * zoom + y - overY >= EDGE_GAP) y -= overY;
    else if (left * zoom + x - overX >= EDGE_GAP) x -= overX;
    else if (boxes.length > 1) return focusViewport(boxes.slice(0, 1), width, height);
  }
  return { x, y, zoom };
}

/**
 * 只读画布的镜头：首屏对准焦点节点，画布尺寸变化后回到同样的焦点，运行推进时跟过去。
 * 用户自己动过画面（`held`）之后不再移动，直到点「定位」。渲染的就是这个按钮，放在 Controls 里。
 */
export function CanvasCamera({ focus, held }: { focus: CanvasFocus; held: RefObject<boolean> }) {
  const flow = useReactFlow();
  const ready = useNodesInitialized();
  const width = useStore((state) => state.width);
  const height = useStore((state) => state.height);
  const shown = useRef<readonly string[] | null>(null);
  const { nodeIds, selectedIds = [], locateLabel } = focus;
  const nodeKey = nodeIds.join('|');
  const selectedKey = selectedIds.join('|');

  const show = useCallback((ids: readonly string[], animate: boolean) => {
    const boxes = ids.flatMap((id) => {
      const node = flow.getInternalNode(id);
      return node?.measured.width && node.measured.height
        ? [{ ...node.internals.positionAbsolute, width: node.measured.width, height: node.measured.height }] : [];
    });
    if (!boxes.length || !width || !height) return;
    shown.current = ids;
    void flow.setViewport(focusViewport(boxes, width, height),
      animate && !deviceReducesMotion() ? { duration: 300 } : undefined);
  }, [flow, width, height]);

  useLayoutEffect(() => {
    if (!ready || held.current) return;
    const ids = selectedKey && shown.current ? shown.current : nodeIds;
    show(ids, shown.current !== null && shown.current.join('|') !== ids.join('|'));
    // nodeKey 代表 nodeIds 的内容，状态刷新产生的新数组不应重新对焦。
  }, [ready, nodeKey, selectedKey, show, held]);

  // 从列表或链接选中的节点可能在画面外；在画布上点选的本来就看得见，不动。画布变窄把它挤出去时也移过去。
  const checked = useRef('');
  useLayoutEffect(() => {
    if (!selectedKey) {
      checked.current = '';
      return;
    }
    if (!ready) return;
    const resizedOnly = checked.current === selectedKey;
    checked.current = selectedKey;
    if (resizedOnly && held.current) return;
    const view = flow.getViewport();
    const visible = selectedIds.some((id) => {
      const node = flow.getInternalNode(id);
      if (!node?.measured.width || !node.measured.height) return false;
      const x = (node.internals.positionAbsolute.x + node.measured.width / 2) * view.zoom + view.x;
      const y = (node.internals.positionAbsolute.y + node.measured.height / 2) * view.zoom + view.y;
      return x >= 0 && y >= 0 && x <= width && y <= height;
    });
    if (!visible) show(selectedIds, true);
    // 只在选中项或画布尺寸变化时检查；用户拖走画面后不再拉回来。
  }, [ready, selectedKey, width, height]);

  return (
    <ControlButton className="canvas-workspace__locate" title={locateLabel} aria-label={locateLabel}
      onClick={() => { held.current = false; show(nodeIds, true); }}>
      <LocateFixed aria-hidden="true" />
    </ControlButton>
  );
}
