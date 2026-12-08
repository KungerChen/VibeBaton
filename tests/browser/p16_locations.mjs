// Use a registry ID and build the one-shot address from the fixture manifest.
// For an unavailable target, use expect: 'note' and the landing reason code.
// Every addressable sub-location has a highlight case. Build panels, tasks,
// milestones and docks use the RUNNING run, sign-off uses the COMPLETED run,
// run.build.decision uses the WAITING_HUMAN run, and run.build.failure uses the
// FAILED run. The notes below cover every landing reason the scripted fixture
// can reach; the two reasons that need a different fixture environment are
// recorded in unitTestCovered with the tests that assert them.

function runAddress(runId, stage, params = {}) {
  const query = new URLSearchParams(params).toString();
  return `#/run/${encodeURIComponent(runId)}/${stage}${query ? `?${query}` : ''}`;
}

/** @type {import('./p16_helpers.mjs').LocationCase[]} */
const cases = [
  // Seeded golden examples.
  {
    id: 'blueprint.setup',
    buildHash: () => '#/blueprint?panel=setup',
    expect: 'highlight',
  },
  {
    id: 'settings.preferences.expression',
    buildHash: () => '#/settings/preferences?group=expression',
    expect: 'highlight',
  },
  {
    id: 'run.build.task',
    buildHash: ({ runs, task_id }) =>
      `#/run/${encodeURIComponent(runs.running)}/build?${new URLSearchParams({ task: task_id })}`,
    expect: 'highlight',
  },

  // Settings: the remaining preference groups, all local-only groups and the
  // pricing dialog. The fixture runs in local mode, so every group is mounted.
  {
    id: 'settings.preferences.appearance',
    buildHash: () => '#/settings/preferences?group=appearance',
    expect: 'highlight',
  },
  {
    id: 'settings.preferences.sound',
    buildHash: () => '#/settings/preferences?group=sound',
    expect: 'highlight',
  },
  {
    id: 'settings.preferences.reading',
    buildHash: () => '#/settings/preferences?group=reading',
    expect: 'highlight',
  },
  {
    id: 'settings.notifications.permission',
    buildHash: () => '#/settings/notifications?group=permission',
    expect: 'highlight',
  },
  {
    id: 'settings.notifications.channels',
    buildHash: () => '#/settings/notifications?group=channels',
    expect: 'highlight',
  },
  {
    id: 'settings.providers.scan',
    buildHash: () => '#/settings/providers?group=scan',
    expect: 'highlight',
  },
  {
    id: 'settings.providers.credentials',
    buildHash: () => '#/settings/providers?group=credentials',
    expect: 'highlight',
  },
  {
    id: 'settings.providers.tools',
    buildHash: () => '#/settings/providers?group=tools',
    expect: 'highlight',
  },
  {
    id: 'settings.assistant.persona',
    buildHash: () => '#/settings/assistant?group=persona',
    expect: 'highlight',
  },
  {
    id: 'settings.project.run-policy',
    buildHash: () => '#/settings/project?group=run-policy',
    expect: 'highlight',
  },
  {
    id: 'settings.project.roles',
    buildHash: () => '#/settings/project?group=roles',
    expect: 'highlight',
  },
  {
    id: 'settings.project.diagnosis',
    buildHash: () => '#/settings/project?group=diagnosis',
    expect: 'highlight',
  },
  {
    id: 'settings.data.lineups',
    buildHash: () => '#/settings/data?group=lineups',
    expect: 'highlight',
  },
  {
    id: 'settings.data.cases',
    buildHash: () => '#/settings/data?group=cases',
    expect: 'highlight',
  },
  {
    id: 'settings.data.session',
    buildHash: () => '#/settings/data?group=session',
    expect: 'highlight',
  },
  {
    id: 'settings.data.about',
    buildHash: () => '#/settings/data?group=about',
    expect: 'highlight',
  },
  {
    // The pricing landing opens the existing dialog; its settings test settles
    // the route after the dialog renders.
    id: 'settings.data.pricing',
    buildHash: () => '#/settings/data?dialog=pricing',
    expect: 'highlight',
  },

  // Build: run.build.task is the seeded case above.
  {
    id: 'run.build.overview',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { panel: 'overview' }),
    expect: 'highlight',
  },
  {
    id: 'run.build.setup',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { panel: 'setup' }),
    expect: 'highlight',
  },
  {
    id: 'run.build.decision',
    buildHash: ({ runs }) => runAddress(runs.waiting, 'build', { panel: 'decision' }),
    expect: 'highlight',
  },
  {
    id: 'run.build.failure',
    buildHash: ({ runs }) => runAddress(runs.failed, 'build', { panel: 'failure' }),
    expect: 'highlight',
  },
  {
    // On a FAILED run panel=decision is the same failure panel as panel=failure.
    id: 'run.build.decision',
    buildHash: ({ runs }) => runAddress(runs.failed, 'build', { panel: 'decision' }),
    expect: 'highlight',
  },
  {
    id: 'run.build.milestone',
    buildHash: ({ runs, milestone_id }) =>
      runAddress(runs.running, 'build', { milestone: milestone_id }),
    expect: 'highlight',
  },
  {
    id: 'run.build.export-case',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { dialog: 'export-case' }),
    expect: 'highlight',
  },
  {
    id: 'run.build.dock.timeline',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { dock: 'timeline' }),
    expect: 'highlight',
  },
  {
    id: 'run.build.dock.terminal',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { dock: 'terminal' }),
    expect: 'highlight',
  },
  {
    id: 'run.build.dock.gates',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { dock: 'gates' }),
    expect: 'highlight',
  },
  {
    id: 'run.build.dock.relay',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { dock: 'relay' }),
    expect: 'highlight',
  },

  // A task address while the WAITING_HUMAN decision owns the drawer: the task
  // node is highlighted, the decision drawer stays, and its pending-selection
  // notice is visible in the screenshot.
  {
    id: 'run.build.task',
    buildHash: ({ runs, task_id }) => runAddress(runs.waiting, 'build', { task: task_id }),
    expect: 'highlight',
  },

  // Sign-off: the COMPLETED run owns a full set of sections and both docks.
  {
    id: 'run.signoff.dock.timeline',
    buildHash: ({ runs }) => runAddress(runs.completed, 'signoff', { dock: 'timeline' }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.dock.terminal',
    buildHash: ({ runs }) => runAddress(runs.completed, 'signoff', { dock: 'terminal' }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.dock.gates',
    buildHash: ({ runs }) => runAddress(runs.completed, 'signoff', { dock: 'gates' }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.dock.relay',
    buildHash: ({ runs }) => runAddress(runs.completed, 'signoff', { dock: 'relay' }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.lineage',
    buildHash: ({ runs }) => runAddress(runs.completed, 'signoff', { section: 'lineage' }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.kpis',
    buildHash: ({ runs }) => runAddress(runs.completed, 'signoff', { section: 'kpis' }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.approvals',
    buildHash: ({ runs }) => runAddress(runs.completed, 'signoff', { section: 'approvals' }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.evidence',
    buildHash: ({ runs }) => runAddress(runs.completed, 'signoff', { section: 'evidence' }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.files',
    buildHash: ({ runs }) => runAddress(runs.completed, 'signoff', { section: 'files' }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.criterion',
    buildHash: ({ runs }) =>
      runAddress(runs.completed, 'signoff', { section: 'evidence', criterion: 1 }),
    expect: 'highlight',
  },
  {
    id: 'run.signoff.task',
    buildHash: ({ runs, task_id }) => runAddress(runs.completed, 'signoff', { task: task_id }),
    expect: 'highlight',
  },

  // Global overlays attach to the Blueprint page; local mode opens all of them.
  {
    id: 'overlay.glossary',
    buildHash: () => '#/blueprint?overlay=glossary',
    expect: 'highlight',
  },
  {
    id: 'overlay.glossary.term',
    buildHash: () => '#/blueprint?overlay=glossary&term=rfc',
    expect: 'highlight',
  },
  {
    id: 'overlay.briefing',
    buildHash: () => '#/blueprint?overlay=briefing',
    expect: 'highlight',
  },
  {
    id: 'overlay.memory',
    buildHash: () => '#/blueprint?overlay=memory',
    expect: 'highlight',
  },
  {
    id: 'overlay.inbox',
    buildHash: () => '#/blueprint?overlay=inbox',
    expect: 'highlight',
  },

  // Lab dialogs and the guided tour.
  {
    id: 'lab.guide',
    buildHash: () => '#/lab?dialog=guide',
    expect: 'highlight',
  },
  {
    id: 'lab.import',
    buildHash: () => '#/lab?dialog=import',
    expect: 'highlight',
  },
  {
    id: 'lab.export',
    buildHash: () => '#/lab?dialog=export',
    expect: 'highlight',
  },
  {
    id: 'lab.tour',
    buildHash: () => '#/lab?overlay=tour',
    expect: 'highlight',
  },

  // Cannot open: the task does not exist on the RUNNING run.
  {
    id: 'run.build.task',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { task: 'M2-T9' }),
    expect: 'note',
    noteReason: 'item_missing',
  },
  // Cannot open: the RUNNING run has no pending decision.
  {
    id: 'run.build.decision',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { panel: 'decision' }),
    expect: 'note',
    noteReason: 'no_decision',
  },
  // Cannot open: criterion 999 is a valid address but the matrix has three rows.
  {
    id: 'run.signoff.criterion',
    buildHash: ({ runs }) =>
      runAddress(runs.completed, 'signoff', { section: 'evidence', criterion: 999 }),
    expect: 'note',
    noteReason: 'item_missing',
  },
  // Cannot open: a sign-off section on a RUNNING run moves to Build and keeps its dock.
  {
    id: 'run.signoff.evidence',
    buildHash: ({ runs }) =>
      runAddress(runs.running, 'signoff', { section: 'evidence', dock: 'timeline' }),
    expect: 'note',
    noteReason: 'stage_mismatch',
  },
  // Cannot open: the decision inbox is unavailable inside Workflow Lab.
  {
    id: 'overlay.inbox',
    buildHash: () => '#/lab?overlay=inbox',
    expect: 'note',
    noteReason: 'not_in_lab',
  },
  // Cannot open: a failure panel needs a FAILED run. The handler reports no
  // explicit reason off FAILED, so the dispatcher settles it as section_missing.
  // The approvals variant needs a sign-off run without approval activity, which
  // this fixture does not seed; GuidedSignOffPanel.test.ts covers that path (see
  // unitTestCovered below).
  {
    id: 'run.build.failure',
    buildHash: ({ runs }) => runAddress(runs.running, 'build', { panel: 'failure' }),
    expect: 'note',
    noteReason: 'section_missing',
  },
  // Cannot open: duplicate query parameter.
  {
    id: 'blueprint.setup',
    buildHash: () => '#/blueprint?panel=setup&panel=setup',
    expect: 'note',
    noteReason: 'invalid_params',
  },
  // Cannot open: unregistered query parameter.
  {
    id: 'blueprint.setup',
    buildHash: () => '#/blueprint?panel=setup&unregistered=1',
    expect: 'note',
    noteReason: 'invalid_params',
  },
  // Cannot open: two primary parameters violate the combination rule.
  {
    id: 'run.build.task',
    buildHash: ({ runs, task_id }) =>
      `${runAddress(runs.running, 'build')}?${new URLSearchParams({ panel: 'overview', task: task_id })}`,
    expect: 'note',
    noteReason: 'invalid_params',
  },
  // Cannot open: the glossary term is not registered.
  {
    id: 'overlay.glossary.term',
    buildHash: () => '#/blueprint?overlay=glossary&term=p16-not-a-term',
    expect: 'note',
    noteReason: 'invalid_params',
  },
  // Cannot open: the settings group is not registered.
  {
    id: 'settings.preferences.expression',
    buildHash: () => '#/settings/preferences?group=p16-not-a-group',
    expect: 'note',
    noteReason: 'invalid_params',
  },
  // Cannot open: the run never reports a stage, so the landing reaches its deadline.
  {
    id: 'run.build.overview',
    buildHash: () => runAddress('run-20261207-160009-dead00', 'build', { panel: 'overview' }),
    expect: 'note',
    noteReason: 'timeout',
  },
];

/**
 * Reasons the disposable fixture cannot drive without changing the fixture or
 * the walkthrough runner. The browser table above still opens each location
 * normally; these reason codes are asserted by the cited unit tests instead.
 */
export const unitTestCovered = [
  {
    id: 'settings.providers.scan',
    reason: 'needs_local',
    test: 'web/src/lib/locationLanding.test.ts',
    scenario: 'settings.providers.scan in a non-local Studio',
  },
  {
    id: 'overlay.briefing',
    reason: 'needs_local',
    test: 'web/src/lib/overlayLanding.test.ts',
    scenario: 'overlay.briefing in a non-local Studio',
  },
  {
    id: 'overlay.inbox',
    reason: 'needs_local',
    test: 'web/src/lib/overlayLanding.test.ts',
    scenario: 'overlay.inbox in a non-local Studio',
  },
  {
    id: 'overlay.memory',
    reason: 'needs_local',
    test: 'web/src/components/assistant/AssistantPanel.test.ts',
    scenario: 'overlay.memory with only the offline guide',
  },
  {
    id: 'run.build.failure',
    reason: 'only_latest_failure',
    test: 'web/src/components/guided/GuidedWorkbench.test.ts',
    scenario: 'panel=failure on a FAILED run that is not the latest failure',
  },
  {
    id: 'run.build.decision',
    reason: 'only_latest_failure',
    test: 'web/src/components/guided/GuidedWorkbench.test.ts',
    scenario: 'panel=decision on a FAILED run that is not the latest failure',
  },
  {
    id: 'run.signoff.approvals',
    reason: 'section_missing',
    test: 'web/src/components/guided/GuidedSignOffPanel.test.ts',
    scenario: 'section=approvals on a sign-off run without approval activity',
  },
];

/** Interactions the one-shot LocationCase shape cannot drive. */
export const interactionCovered = [
  {
    id: 'run.build.failure',
    test: 'web/src/components/guided/GuidedWorkbench.test.ts',
    scenario: 'panel=failure, then Later: the failure banner is highlighted',
  },
  {
    id: 'run.build.task',
    test: 'web/src/components/guided/GuidedWorkbench.test.ts',
    scenario: 'task address while a decision is pending: the drawer keeps the decision and shows its notice',
  },
];

export default cases;
