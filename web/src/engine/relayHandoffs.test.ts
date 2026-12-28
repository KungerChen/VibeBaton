import { describe, expect, test } from 'vitest';
import type { RunHandoff } from '../api/client';
import type { LiveRunSnapshot } from '../types/graph';
import { graphToFlow } from './flowAdapter';
import { buildLiveRunGraph, PANEL_SYNTHESIZER_NODE_ID } from './liveRunGraph';
import { handoffIdForEdge, handoffRefFromNodeId, relayEdges, UNRECORDED_EDGE_STYLE } from './relayHandoffs';

const handoff = (id: string, recorded: unknown) => ({ id, recorded }) as RunHandoff;

const running = (milestones: LiveRunSnapshot['milestones'], tasks: LiveRunSnapshot['tasks']) => buildLiveRunGraph({
  run: { id: 'r1', status: 'RUNNING' }, milestones, tasks, events: [], quotas: [],
}, 'en');

describe('edge to handoff mapping', () => {
  test('live node ids become handoff ends', () => {
    expect(['live-planner', 'live-task-M1-T2', 'live-ms-M1', 'live-final-gate'].map(handoffRefFromNodeId))
      .toEqual(['planner', 'task:M1-T2', 'milestone:M1', 'final_gate']);
    expect(['live-task-', 'live-ms-', PANEL_SYNTHESIZER_NODE_ID, 'live-panel-specialist-a'].map(handoffRefFromNodeId))
      .toEqual([null, null, null, null]);
  });

  test('every plan edge, with or without tasks and milestones, maps to the server handoff id; panel edges map to nothing', () => {
    expect(handoffIdForEdge('live-planner', 'live-ms-M1')).toBe('planner>milestone:M1');
    expect(handoffIdForEdge('live-planner', 'live-final-gate')).toBe('planner>final_gate');
    expect(handoffIdForEdge(PANEL_SYNTHESIZER_NODE_ID, 'live-planner')).toBeNull();
    expect(handoffIdForEdge('live-panel-specialist-a', PANEL_SYNTHESIZER_NODE_ID)).toBeNull();
    const { graph } = running(
      [{ id: 'M1', status: 'PASSED' }, { id: 'M2', status: 'RUNNING' }],
      [{ id: 'T1', milestone_id: 'M1', status: 'PASSED' }, { id: 'T2', milestone_id: 'M2', status: 'RUNNING' }],
    );
    expect(graph.edges.map(({ source, target }) => handoffIdForEdge(source, target))).toEqual([
      'planner>task:T1', 'task:T1>milestone:M1', 'milestone:M1>task:T2', 'task:T2>milestone:M2', 'milestone:M2>final_gate',
    ]);
  });
});

describe('recorded and planned-only edges', () => {
  const view = running([{ id: 'M1', status: 'RUNNING' }],
    [{ id: 'T1', milestone_id: 'M1', status: 'PASSED' }, { id: 'T2', milestone_id: 'M1', status: 'RUNNING' }]);
  const { edges } = graphToFlow(view.graph, view.nodeStates);
  const byId = <T extends { id: string }>(list: T[], id: string) => list.find((edge) => edge.id === id);
  const intoT1 = 'live-edge-live-planner-to-live-task-T1';
  const t1Out = 'live-edge-live-task-T1-to-live-ms-M1';
  const intoT2 = 'live-edge-live-planner-to-live-task-T2';

  test('a recorded handoff keeps the live look; recorded=false, a missing entry and a list not loaded are dashed and never failed', () => {
    // The graph itself marks these edges active or walked.
    expect([intoT1, t1Out].every((id) => view.traversedEdgeIds.has(id)) && view.activeEdgeIds.has(intoT2)).toBe(true);
    const handoffs = [handoff('planner>task:T1', true), handoff('task:T1>milestone:M1', false), handoff('planner>task:T2', true)];
    const failed = new Set([intoT1, t1Out, intoT2]);
    const shown = relayEdges(edges, handoffs, view.activeEdgeIds, view.traversedEdgeIds, failed);
    expect(byId(shown.edges, intoT1)).toEqual({ ...byId(edges, intoT1), data: { recorded: true } });
    expect(byId(shown.edges, t1Out)).toMatchObject({
      className: 'guided-relay__edge--unrecorded', style: UNRECORDED_EDGE_STYLE, data: { recorded: false },
    });
    // T2 into the milestone has no entry in the list at all.
    expect(byId(shown.edges, 'live-edge-live-task-T2-to-live-ms-M1')).toMatchObject({ data: { recorded: false }, style: UNRECORDED_EDGE_STYLE });
    expect(shown.traversedEdgeIds).toEqual(new Set([intoT1, intoT2]));
    expect(shown.activeEdgeIds).toEqual(new Set([intoT2]));
    expect(shown.failedEdgeIds).toEqual(new Set([intoT1, intoT2]));

    // A passed node does not make its edge recorded, and an entry without an id does not match an edge without a handoff.
    expect(view.nodeStates['live-task-T1']).toBe('passed');
    const panelEdge = { id: 'panel', source: 'live-panel-specialist-a', target: PANEL_SYNTHESIZER_NODE_ID };
    for (const none of [null, [], [handoff('', true)]]) {
      const planned = relayEdges([...edges, panelEdge], none, new Set([intoT2, 'panel']), view.traversedEdgeIds, failed);
      expect(planned.edges.every((edge) => edge.data?.recorded === false && edge.style?.strokeDasharray === '6 5')).toBe(true);
      expect([planned.activeEdgeIds, planned.traversedEdgeIds, planned.failedEdgeIds].map((ids) => ids.size)).toEqual([0, 0, 0]);
    }
  });

  test('reads the list once however many edges there are, and the first entry for an id wins', () => {
    let reads = 0;
    const counted = (id: string, recorded: unknown) => ({ get id() { reads += 1; return id; }, recorded }) as RunHandoff;
    const ids = Array.from({ length: 100 }, (_, index) => `T${index}`);
    const many = ids.map((id) => ({ id, source: 'live-planner', target: `live-task-${id}`, label: id }));
    const handoffs = [counted('planner>task:T0', true), counted('planner>task:T1', false), counted('planner>task:T2', 1),
      ...ids.map((id) => counted(`planner>task:${id}`, id !== 'T0'))];
    const shown = relayEdges(many, handoffs, new Set(ids), new Set(), new Set());
    expect(reads).toBe(handoffs.length);
    expect(shown.edges.map(({ id, label }) => [id, label])).toEqual(ids.map((id) => [id, id]));
    expect(ids.filter((id) => !shown.activeEdgeIds.has(id))).toEqual(['T1', 'T2']);
    expect(shown.edges.filter((edge) => !edge.data?.recorded).map((edge) => edge.id)).toEqual(['T1', 'T2']);
  });
});
