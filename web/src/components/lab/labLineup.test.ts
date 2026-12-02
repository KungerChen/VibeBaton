import { describe, expect, test } from 'vitest';
import { flagship_4tier, specialist_panel, starter_2tier } from '../../data/presets';
import type { WorkflowGraph } from '../../types/graph';
import { lineupFromGraph } from './labLineup';

describe('lineupFromGraph', () => {
  test('extracts roles, model_overrides, and mode from flagship_4tier without topology fields', () => {
    const handoff = lineupFromGraph(flagship_4tier);

    expect(Object.keys(handoff).sort()).toEqual(['mode', 'model_overrides', 'roles']);
    expect(handoff.mode).toBe('overnight');
    expect(handoff.roles).toEqual({
      brainstorm_and_final_gate: 'host_native',
      tactical_planner: 'claude_sub',
      critical_executor: 'codex_sub',
      bulk_worker: 'dsh_opencode',
      micro_orchestrator: 'codex_sub',
      milestone_reviewer: 'claude_sub',
    });
    expect(handoff.model_overrides).toEqual({
      brainstorm_and_final_gate: 'host_native:gemini-4-neon-high',
      tactical_planner: 'claude_sub:fable@high',
      critical_executor: 'codex_sub:gpt-6.2-sol@max',
      bulk_worker: 'dsh_opencode:deepseek-v4.1-flash@max',
      micro_orchestrator: 'codex_sub:gpt-6.2-astra@xhigh',
      milestone_reviewer: 'claude_sub:opus@high',
    });

    const json = JSON.stringify(handoff);
    for (const forbidden of ['nodes', 'edges', 'position', 'flagship_4tier', 'max_loops']) {
      expect(json).not.toContain(forbidden);
    }
  });

  test('maps general/small_project categories to overnight and panel category to panel mode', () => {
    expect(lineupFromGraph(starter_2tier).mode).toBe('overnight');
    expect(lineupFromGraph(specialist_panel).mode).toBe('panel');

    const panelGraph: WorkflowGraph = { ...flagship_4tier, category: 'panel' };
    expect(lineupFromGraph(panelGraph).mode).toBe('panel');
  });

  test('uses pinned assigned_model, prefixes unprefixed models, skips incomplete nodes, and keeps first duplicate role', () => {
    const graph: WorkflowGraph = {
      schema_version: '1.0',
      id: 'custom_lab_graph',
      name: 'Custom Lab Graph',
      category: 'general',
      nodes: [
        {
          id: 'n_pinned',
          type: 'planner_node',
          label: 'Pinned Planner',
          role: 'tactical_planner',
          config: {
            provider: 'claude_sub',
            model: 'sonnet@high',
            pinned: true,
            assigned_model: 'claude_sub:claude-opus-5-5@medium',
          },
        },
        {
          id: 'n_unprefixed',
          type: 'worker_node',
          label: 'Bulk Worker',
          role: 'bulk_worker',
          config: {
            provider: 'dsh_opencode',
            model: 'deepseek-v4.1-flash@max',
          },
        },
        {
          id: 'n_gate',
          type: 'gate_node',
          label: 'Gate',
          config: { max_loops: 2 },
        },
        {
          id: 'n_human_missing_provider',
          type: 'human_gate_node',
          label: 'Human gate No Provider',
          role: 'brainstorm_and_final_gate',
          config: {},
        },
        {
          id: 'n_human_missing_role',
          type: 'human_gate_node',
          label: 'Human gate No Role',
          config: { provider: 'claude_sub', model: 'claude-opus-5-5@medium' },
        },
        {
          id: 'n_duplicate_worker',
          type: 'worker_node',
          label: 'Duplicate Worker',
          role: 'bulk_worker',
          config: {
            provider: 'codex_sub',
            model: 'gpt-6.1-terra@max',
          },
        },
      ],
      edges: [],
    };

    const handoff = lineupFromGraph(graph);
    expect(handoff).toEqual({
      mode: 'overnight',
      roles: {
        tactical_planner: 'claude_sub',
        bulk_worker: 'dsh_opencode',
      },
      model_overrides: {
        tactical_planner: 'claude_sub:claude-opus-5-5@medium',
        bulk_worker: 'dsh_opencode:deepseek-v4.1-flash@max',
      },
    });
  });
});
