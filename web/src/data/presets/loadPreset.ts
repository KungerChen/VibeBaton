import { validateGraph } from '../../engine/localSimulator';
import type { WorkflowGraph, WorkflowNode } from '../../types/graph';

// JSON 导入会把枚举字面量推断成 string，其余字段仍由编译器检查。
type PresetJson = Omit<WorkflowGraph, 'category' | 'cost_tier' | 'nodes'> & {
  category: string;
  cost_tier: string;
  nodes: (Omit<WorkflowNode, 'type'> & { type: string })[];
};

export function loadPreset(id: string, preset: PresetJson): WorkflowGraph {
  const graph = preset as WorkflowGraph;
  const { valid, errors } = validateGraph(graph);
  if (!valid) throw new Error(`预设 ${id} 校验失败：${errors.join('，')}`);
  if (preset.id !== id || preset.schema_version !== '1.0'
    || !['same_family', 'bulk_batch', 'small_project', 'audit', 'panel', 'general'].includes(preset.category)
    || !['low', 'medium', 'high'].includes(preset.cost_tier)) {
    throw new Error(`预设 ${id} 的标识、版本、分类或成本等级无效`);
  }
  return graph;
}
