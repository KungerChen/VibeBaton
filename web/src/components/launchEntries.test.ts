import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, test, vi } from 'vitest';
import appSource from '../App.tsx?raw';
import { BatonApiClient } from '../api/client';
import { starter_2tier } from '../data/presets';
import { MESSAGES } from '../i18n/messages';
import { RightInspector } from './RightInspector';

const sources = import.meta.glob<string>(['../**/*.ts', '../**/*.tsx', '../**/*.css'], { query: '?raw', import: 'default', eager: true });
const source = (name: string) => Object.entries(sources).find(([path]) => path.endsWith(`/${name}`))?.[1] ?? '';
const label = MESSAGES.en.inspector.startRealRun;

describe('Phase 3 launch & defaults entries', () => {
  test('opens project defaults from the workbench budget entry', () => {
    expect(appSource).toContain('<SettingsCentre');
    expect(appSource).toContain("onOpenBudget={() => openSettings('project', { group: 'run-policy' })}");
  });

  test('App mounts LabHost with onLaunchWithLineup when mode === local and navigates back to blueprint', () => {
    expect(appSource).toContain('<LabHost');
    expect(appSource).toMatch(/<LabHost[\s\S]*?onLaunchWithLineup=\{mode\s*===\s*'local'/);
    expect(appSource).toMatch(/view:\s*'blueprint'/);
  });

  test('the old start dialog is gone from the source tree', () => {
    const remaining = Object.entries(sources)
      .filter(([path, text]) => !path.endsWith('/launchEntries.test.ts') && text.includes('StartRunModal'))
      .map(([path]) => path);
    expect(remaining).toEqual([]);
    expect(source('App.tsx')).toContain('GuidedWorkbench');
  });

  test('the Lab inspector has no real-run launch control', () => {
    expect(renderToStaticMarkup(createElement(RightInspector, {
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
    }))).not.toContain(label);
  });
});
