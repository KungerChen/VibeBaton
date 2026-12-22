import { expect, test } from 'vitest';
import { simulateGraph, validateGraph } from '../../engine/localSimulator';
import { SCENARIOS } from '../../types/graph';
import { specialist_panel } from './specialist_panel';
import raw from '../../../../presets/specialist_panel.baton.json';

test('specialist_panel matches the repository preset', () => {
  expect(specialist_panel).toStrictEqual(raw);
});

test('specialist_panel validates as a panel preset with eight nodes', () => {
  const validation = validateGraph(specialist_panel);

  expect(validation).toMatchObject({ valid: true, errors: [], warnings: [] });
  expect(specialist_panel.category).toBe('panel');
  expect(specialist_panel.cost_tier).toBe('medium');
  expect(specialist_panel.nodes).toHaveLength(8);
});

test.each(SCENARIOS)('%s simulation succeeds', (scenario) => {
  expect(simulateGraph(specialist_panel, scenario).status).toBe('completed');
});
