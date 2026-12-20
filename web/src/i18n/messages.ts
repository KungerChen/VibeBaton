import type { DecisionKind } from '../api/client';
import type { CrossReviewIneligibleReason } from '../components/guided/crossReview';
import type { TourStepId } from '../components/tour/tourSteps';
import type { PlanLintCheck } from '../engine/planLint';
import type { ReasonCode } from '../lib/locationLanding';
import type { ApprovalGate, ApprovalPreset } from '../policy/approvalPolicy';
import type { AttentionCategory, BudgetProfile, CostTier, ExecutionState, NodeType, PresetCategory, Scenario, TraceKind } from '../types/graph';

export type Locale = 'en' | 'zh';

// M3 Guided contract: all new Guided leaf copy lives under guided.m3.
// The recommendation reason names match the server's workflow.<reason_code> keys.
const GUIDED_M3_EN = {
  stepper: {
    aria: 'Guided progress',
    setup: 'Workspace',
    blueprint: 'Blueprint',
    build: 'Build',
    signoff: 'Sign-off',
    current: 'Current step',
    completed: 'Completed step',
  },
  cliSummary: {
    title: 'Coding tools',
    ready: 'Ready',
    needsSignIn: 'Sign-in needed',
    missing: 'Not installed',
    prerequisite: 'Prerequisite needed',
    scan: 'Scan tools',
    scanning: 'Scanning tools...',
    rescan: 'Scan again',
    details: 'Show tool details',
    hideDetails: 'Hide tool details',
    empty: 'No coding tools found yet.',
  },
  installConfirm: {
    title: 'Install coding tool?',
    description: 'This runs the command below on this computer. After it installs, you usually still need to click Sign in.',
    command: 'Installation command',
    confirm: 'Install',
    cancel: 'Cancel',
    installing: 'Installing...',
    success: 'Installation finished. Scan again to check readiness.',
    failed: 'Installation failed.',
  },
  signin: {
    title: 'Sign in to continue',
    description: 'Complete sign-in in the opened window, then scan again.',
    action: 'Open sign-in',
    opening: 'Opening sign-in...',
    highlight: 'Sign-in is required for this tool.',
    failed: 'Could not open sign-in.',
  },
  l0Model: {
    label: 'Architect model',
    auto: 'Automatic selection',
    selected: 'Selected model',
    unavailable: 'No ready models found.',
    loading: 'Loading models...',
    failed: 'Could not load models.',
    retry: 'Retry loading models',
    change: 'Change model',
    recommended: 'Recommended',
    toolNotReady: 'Tool not ready',
  },
  brainstorm: {
    respondingModel: 'Responded with',
    requestedModel: 'Requested model',
    modelUnknown: 'Model not reported',
    offlineGuard: 'The model did not reply this time; the blueprint keeps the previous round.',
    retry: 'Try again',
    retrying: 'Retrying...',
    preservedDraft: 'Your current draft is preserved.',
    stale: 'The session changed during this turn. Reload it before retrying.',
    workspaceChanged: 'The workspace changed. Reopen the original project before sending again.',
    reload: 'Reload session',
  },
  launch: {
    title: 'Ready to build',
    upgrades: {
      title: 'Newer models available',
      unverified: 'Not verified on this device',
      effort: 'Thinking effort',
      samePrice: 'Price unchanged',
      noPrice: 'Price unavailable',
      rates: 'Input / output / cached input (USD per million tokens)',
      all: 'Replace all',
      choose: 'Choose individually',
      apply: 'Replace selected models',
      skip: 'Skip this time',
      dismiss: 'Do not remind me again',
      queryFailed: 'Could not check for newer models. You can still start.',
      dismissFailed: 'Could not save your reminder preference.',
      projectFailed: 'Could not update project models.',
      projectSkipped: 'Project models skipped',
      sceneFailed: 'Could not save scenes. Earlier project changes are still in effect.',
    },
    action: 'Review and start',
    launching: 'Starting build...',
    retry: 'Retry start',
    confirm: 'Confirm and start',
    blocked: 'Complete the blueprint and select a ready team before starting.',
    uncertain: 'The start result is unknown. Retry with the same request to check.',
    preflightFailed: 'The selected team is no longer ready. Review the available options.',
    notReadyTitle: 'Some roles cannot start',
    notReady: {
      notInstalled: (tool: string, role: string) => `${tool} for ${role} is not installed`,
      notAuthenticated: (tool: string, role: string, command: string) =>
        `${tool} for ${role} is not signed in. Run \`${command}\` in a terminal.`,
      notAuthenticatedPrompt: (tool: string, role: string, command: string) =>
        `${tool} for ${role} is not signed in. Run \`${command}\` and follow the prompts to sign in.`,
      missingKey: (tool: string, role: string, key: string) =>
        `${tool} for ${role} is missing an API key. Check ${key}.`,
      unknown: (tool: string, role: string) => `${tool} for ${role} is unavailable. Run \`baton doctor\` to check.`,
    },
    fallbackTitle: 'Using fallback models',
    fallbackOnly: (role: string, provider: string, fallback: string) =>
      `${role} is using fallback ${fallback} because ${provider} is not ready.`,
    activeRun: 'A build is already active.',
    flowLean: 'Lean flow: one model builds it and another reviews it, with no separate planning step. The checks and your final sign-off still run.',
    flowFull: 'Full flow: the work is planned first, then built and reviewed.',
    flowFullSmall: 'Full flow: the work is planned first. Small projects are split into fewer tasks and skip the per-task review; the tests and the final check still run.',
    flowWhy: {
      size_not_small: 'The lean flow is only for small projects.',
      panel_mode: 'The lean flow is not used while the specialist panel is on.',
      no_verification_command: 'The lean flow needs a check command in the document that can run as written.',
      lean_flow_off: 'You turned the lean flow off for this run.',
    },
    flowChecking: 'Checking which flow this run will use...',
    flowInherited: 'A revision keeps the flow setting of the previous run.',
    leanSwitch: 'Use the lean flow',
    pauseAfterPlan: 'Pause after planning',
    pauseAfterPlanHint: 'The run pauses once the plan is ready so you can change task and milestone models, then confirm to start building.',
    thisRunOnly: 'This run only',
    projectDefault: 'Project default',
    approvalPolicy: 'Approval policy',
    confirmTitle: 'Check what this run will use',
    confirmDocument: 'Document',
    untitled: 'Untitled document',
    confirmTeam: 'Team',
    confirmMode: 'How it runs',
    modePanel: 'Specialist panel first, then automatic build',
    confirmFlow: 'Flow',
    confirmBudget: 'Budget profile',
    budgetLoading: 'Loading...',
    budgetUnavailable: 'Could not read the project budget.',
    changeBudget: 'Change in project settings',
    lineupByBudget: (budget: string) => `Lineup recommended for "${budget}" budget`,
    lineupCustomBudget: 'Custom lineup - does not change with the budget profile',
    missingSections: 'The document is missing these sections: {sections}. You can still start the build.',
    back: 'Back',
    bindingsTitle: 'Acceptance checks',
    bindingsNote: 'Confirm which check commands verify each numbered criterion; clear a row to check it yourself.',
    bindingsLoading: 'The architect model is matching check commands to the criteria...',
    bindingsUnavailable: 'No suggestion came back. You can still start, or tick the commands yourself.',
    bindingsNone: 'The document has no numbered acceptance criteria or runnable check commands.',
    bindingsClear: 'Clear',
    bindingsNoBinding: 'No binding, checked by a person',
    defaultLineupNotice: 'This project has no config of its own yet, so the default lineup is used',
    defaultLineupOpenConfig: 'Open project config',
  },
  lineup: {
    title: 'Team lineup',
    firstUse: {
      title: 'Recommended lineup',
      accept: 'Use recommended lineup',
      manual: 'Configure it myself',
      saving: 'Saving lineup...',
      failed: 'Could not save the lineup. Please try again.',
      blocked: 'Go back to accept the recommended lineup or change a role here.',
      autoTeamHint: 'Confirm a lineup in Guided Studio first.',
      newModel: 'New model available',
    },
    description: 'Pick a tool, model and thinking effort for each role, for this run only. To reuse the team later, open Settings > This device > Saved lineups and choose Save current lineup.',
    leanNote: 'The lean flow calls only these two roles. Turn the lean flow off above to change the others.',
    open: 'Adjust team',
    close: 'Close team lineup',
    role: 'Role',
    provider: 'Tool',
    channel: 'Channel',
    model: 'Model',
    effort: 'Thinking effort',
    defaultModel: 'Tool default',
    preset: 'Workflow preset',
    useRecommendation: 'Use recommended team',
    save: 'Apply team',
    cancel: 'Cancel',
    unavailable: 'This selection is not ready.',
    missing: 'No complete team is available.',
    changed: 'Team updated.',
    sceneMode: {
      domains: {
        backend: 'Backend',
        frontend: 'Frontend',
        copy: 'Writing',
      },
      scenes: {
        backend_core: 'Backend core',
        backend_bulk: 'Backend bulk',
        frontend_core: 'Frontend core',
        frontend_bulk: 'Frontend bulk',
        copy_core: 'Writing core',
        copy_bulk: 'Writing bulk',
      },
      slots: {
        review: 'Review',
        execute: 'Build',
      },
      sceneColumn: 'Task type',
      useLineup: 'Lineup default',
      offer: {
        title: 'Turn on task routing?',
        intro: (models: number, families: number) =>
          `Found ${models} usable models across ${families} families. When on, build and per-task review route to the models below by task type.`,
        fallback: 'When a routed model is unavailable, the lineup model for that role takes over.',
        ranking: (date: string) => `Some picks were filled using the ${date} Arena leaderboard.`,
        where: (settingsName: string, section: string, group: string) =>
          `Change or toggle this anytime in ${settingsName} > ${section} > ${group}.`,
        turnOn: 'Turn on',
        keepOff: 'Keep off',
        saveFailed: 'Could not save. Please try again.',
      },
      launchLine: 'Task routing on: build and per-task review route by task type, with lineup fallback.',
      launchAdjust: 'Adjust',
      settings: {
        switchLabel: 'Task routing',
        switchDescription: 'Route build and per-task review by task type. Falls back to the lineup when unavailable.',
        model: 'Model',
        effort: 'Effort',
        cellLabel: (scene: string, slot: string, field: string) => `${scene}, ${slot}, ${field}`,
        fallbackNote: (core: string, bulk: string, review: string) =>
          `Unassigned or unavailable slots use the lineup: ${core} for core build, ${bulk} for bulk build, ${review} for review.`,
        coreReviewNote: 'A core review slot left on the lineup default gets no per-task review; the milestone review covers it.',
        dropped: (scene: string, slot: string, target: string) =>
          `${scene} (${slot}): ${target} is unavailable; using lineup.`,
        adjusted: (scene: string, slot: string, before: string, after: string) =>
          `${scene} (${slot}): ${before} changed to ${after} (the saved setting is not supported).`,
        restore: 'Reset to recommended',
      },
    },
  },
  recommendation: {
    title: 'Recommended plan',
    fallback: 'A fallback was selected',
    size: 'Project size',
    small: 'Small',
    medium: 'Medium',
    large: 'Large',
    sizeWords: { small: 'small', medium: 'medium-sized', large: 'large' },
    unknownSize: 'Size not specified',
    unknownReason: 'Review the recommended workflow and team.',
    mode: 'Workflow',
    interactive: 'Interactive',
    overnight: 'Automatic build',
    panel: 'Specialist panel',
    panelHelp: 'Before building, several models review the plan from different angles. Safer, but slower and uses more credits.',
    panelUnavailable: 'Not available right now: ',
    panelPartial: 'Some specialists are not ready ({names}); the panel would run with the others.',
    panelMembers: 'Specialists for this run:',
    panelRanking: 'Picked by Arena leaderboard ranks as of {date} (Arena, CC BY 4.0).',
    panelCustom: 'You chose these specialists.',
    panelEdit: 'Change specialists',
    panelEditNote: 'Pick the tool, model and thinking effort for each angle. The three angles stay the same.',
    panelSameModel: 'All the specialists are the same model. Pick a different model for at least one of them, or the run cannot start.',
    panelReset: 'Use the recommended specialists',
    panelAutoTeam: 'Auto-assemble specialists next time',
    panelAutoTeamHint: 'On by default. Your edits always win for this run; turn off to reuse your last custom specialists next time.',
    panelSaveReminder: 'These specialists apply to this run only. Once the run starts they are remembered, so you can restore them next time in one click.',
    panelRestoreLast: 'Restore last custom specialists',
    crossReviewHelp: "After the specialists report, one specialist per model reads the other models' reports, endorses or challenges each point with evidence, and then the synthesizer combines them.",
    panelPerspectives: { 'UX & Copy': 'UX & Copy', 'Visual & Structure': 'Visual & Structure', 'Source & Safety': 'Source & Safety' } as Record<string, string>,
    substitutions: 'Provider substitutions',
    previousTeam: 'Previous team retained',
    sizeChanged: 'Project size changed',
    headlines: {
      small_eco: 'This is a {size} project, so a lean team will build it automatically.',
      medium_relay: 'This is a {size} project, so the team below will build it automatically.',
      large_panel: 'This is a {size} project, so specialists review the plan first and the team below builds it automatically.',
      large_relay: 'This is a {size} project. The team below will build it automatically; the specialist panel is not fully ready.',
      custom_lineup_kept: 'This is a {size} project, and your own team below will build it automatically.',
      no_lineup: 'No ready team yet. Connect a coding tool in Workspace first.',
    },
    reasons: {
      size_from_model: 'The architect model sized this as a {size} project.',
      size_estimated: 'Judged a {size} project from what the blueprint lists.',
      size_defaulted_to_medium: 'No size was given, so it is treated as medium-sized.',
      small_eco: 'Planning and review keep strong models; the building work uses faster, cheaper ones.',
      medium_relay: 'Planning, implementation, and milestone review use dedicated roles.',
      large_panel: 'Every specialist is ready, so the panel can review the plan first.',
      large_relay: 'The tactical planner breaks down the work before implementation and milestone review.',
      effort_adjusted: 'A saved thinking-effort setting was not offered by its tool, so it was changed to one that is.',
      custom_lineup_kept: 'You changed the team yourself, so it is kept as it is.',
      eco_model_unavailable: 'No lighter model is ready, so the regular team is used.',
      provider_substituted: 'A tool that is not ready was replaced with a ready one.',
      no_ready_provider: 'No tool is ready. Set up a coding tool or an API key in Workspace.',
      lineup_unavailable: 'A complete ready team could not be put together.',
      synthesizer_not_configured: 'The panel has no summarizing model set up.',
      synthesizer_provider_unavailable: 'The tool that summarizes the panel is not ready.',
      synthesizer_credentials_missing: 'The tool that summarizes the panel needs an API key.',
      panelist_unavailable: 'No panel specialist is ready.',
      panel_needs_two_models: 'The specialist panel needs at least two different models, and only one is ready. Reviewing with the same model again adds little.',
      panelist_not_ready: 'Some panel specialists are not ready: {names}.',
    },
  },
  workflowSwitch: {
    label: 'Workflow',
    switchToPanel: 'Switch to specialist panel',
    switchToOvernight: 'Switch to automatic build',
    switchToInteractive: 'Switch to interactive',
    switchAction: 'Switch workflow',
    dismiss: 'Keep current',
    panel: 'Specialist panel',
    overnight: 'Automatic build',
    interactive: 'Interactive',
    disabled: 'The specialist panel is not available right now.',
    changed: 'Workflow updated.',
  },
  humanGate: {
    title: 'Decision needed',
    description: 'Review the current decision before continuing.',
    task: 'Task',
    run: 'Run',
    note: 'Your note',
    approve: 'Approve',
    reject: 'Request changes',
    submit: 'Submit decision',
    submitting: 'Submitting...',
    close: 'Close',
    stale: 'This decision is no longer available. Refresh the run.',
    failed: 'Could not submit the decision.',
  },
  failed: {
    title: 'Build failed',
    description: 'Review the failure details and decide how to continue.',
    details: 'Failure details',
    noDetails: 'No failure details were reported.',
    retry: 'Retry failed work',
    replan: 'Stop & replan',
    stopping: 'Stopping...',
    replanHint: 'Stop the run, then revise the blueprint using the failure context.',
    decisionTitle: (shortId: string) => `Run ${shortId} failed and needs a decision from you`,
    retryHint: 'Retry runs the failed tasks and milestones again with fresh attempts. Work that already passed is kept.',
    later: 'Decide later',
  },
  diagnosis: {
    title: 'Failure diagnosis',
    failedTask: 'Failed task',
    moreTasks: (count: number) => `Plus ${count} more`,
    attempts: 'Attempts',
    modelTime: 'Model time',
    lastExitCode: 'Last gate exit code',
    notRecorded: 'Not recorded',
    loading: 'Reading the diagnosis...',
    loadFailed: 'The diagnosis could not be read.',
    none: 'No diagnosis yet.',
    running: 'A model is diagnosing this failure. The result appears here when it is ready.',
    starting: 'Starting the diagnosis...',
    failedStatus: 'The diagnosis did not finish.',
    skipped: 'The failure was not diagnosed.',
    superseded: 'This diagnosis belongs to an earlier failure and is kept for reading only.',
    reasons: {
      read_only_violation: 'The model tried to change files, so its result was discarded.',
      isolation_error: 'A read-only copy of the repository could not be prepared.',
      provider_error: 'The model call failed.',
      invalid_output: 'The model reply could not be read.',
      interrupted: 'The diagnosis stopped before it reported back.',
      limit_reached: 'The run has reached its usage limit.',
      disabled: 'Automatic diagnosis is off for this project.',
      no_read_only_target: 'No configured model can run read-only.',
    },
    categories: {
      transient: 'Likely transient',
      deterministic: 'Repeats every time',
      undetermined: 'Cause unclear',
    },
    caveat: 'Model analysis, may be wrong',
    analysisBy: (model: string) => `Analysis by ${model}`,
    diagnose: 'Ask a model to diagnose',
    rediagnose: 'Diagnose again',
    viewFull: 'View full diagnosis and ask',
    retryWithNote: 'Retry with a note',
    retryWithScope: (count: number) => count === 1
      ? 'Add 1 file to the allowed paths and retry'
      : `Add ${count} files to the allowed paths and retry`,
    retryWithTimeout: (seconds: number) => `Extend the gate timeout to ${seconds} seconds and retry`,
    confirm: {
      title: 'Confirm before retrying',
      task: 'Task',
      addPaths: 'Files added to the allowed paths',
      timeout: 'New gate timeout',
      timeoutValue: (from: number, to: number) => `From ${from} to ${to} seconds per gate run`,
      note: 'Note passed to the executor',
      noteFromDiagnosis: 'Written by the diagnosis and forwarded by you.',
      noteFromYou: 'Written by you.',
      noNote: 'No note is added.',
      recorded: 'This is recorded in the run history. The gate runs again before the task can pass.',
      submit: 'Confirm and retry',
      cancel: 'Cancel',
      working: 'Retrying...',
    },
    dialog: {
      title: (shortId: string) => `Failure diagnosis for run ${shortId}`,
      factsTitle: 'Run record (logged facts, not model output)',
      analysisTitle: 'Model analysis',
      chatTitle: 'Follow-up questions',
      modelChoice: 'Diagnosis model',
      readOnly: 'Follow-up questions are read-only and never change the repository. To retry or adjust, close this dialog and confirm in the failed-run card.',
      avoidsFailedModel: 'The diagnosis model differs from the executor that failed',
      sameAsFailedModel: 'The diagnosis model is the executor that failed and may share its blind spots',
      rediagnose: 'Diagnose again with the selected model',
      noReport: 'No report yet.',
      question: 'Your question',
      send: 'Send',
      sending: 'Sending...',
      chatUnavailable: 'Questions open once the current diagnosis is complete.',
      modelLabel: 'Model',
    },
    facts: {
      status: 'Run status',
      mode: 'Mode',
      startedAt: 'Started',
      finishedAt: 'Finished',
      earlierRetries: 'Earlier retries',
      task: 'Task',
      exitCodes: 'Gate exit codes',
      verifyCmd: 'Verification command',
      allowedPaths: 'Allowed paths',
      anyPath: 'Any path',
      outOfScope: 'Failing tests outside the allowed paths',
      none: 'None',
      lastError: 'Last error',
      calls: 'Model calls',
      gateOutput: 'Last gate output',
    },
    errors: {
      RUN_NOT_FAILED: 'The run is no longer failed. Refresh it to see where it stands.',
      DIAGNOSIS_IN_PROGRESS: 'A diagnosis is already running for this run.',
      DIAGNOSIS_STALE: 'This diagnosis belongs to an earlier failure, so the diagnosis was read again. Choose from the latest one, or retry without it.',
      RUN_LIMIT_REACHED: 'The run has reached its usage limit, so no model was called.',
      NO_READ_ONLY_TARGET: 'No ready model can run a read-only diagnosis.',
      PROVIDER_ERROR: 'The model call failed. Try again or pick another model.',
      UNKNOWN_DIAGNOSIS: 'This diagnosis is not complete or no longer exists. Read the diagnosis again.',
      RUN_BUSY: 'The run is busy or another run is active in this repository. Wait for it to finish, then retry.',
    },
    requestRejected: (detail: string) => `The server rejected this request: ${detail}`,
  },
  signOff: {
    title: 'Review and sign off',
    baseBranch: 'Base branch',
    baseSha: 'Base at launch',
    startSha: 'Run start',
    resultSha: 'Run result',
    currentBaseSha: 'Current base',
    mergedSha: 'Merged commit',
    parentRun: 'Previous run',
    currentRun: 'Current run',
    approve: 'Approve & merge',
    merging: 'Merging...',
    merged: 'Changes merged.',
    reintegrated: 'Changes were integrated with the updated base and merged.',
    gateFailed: 'Not merged. The base branch was not updated.',
    conflict: 'Changes conflict with the current base.',
    background: {
      progressLabel: 'Approval progress',
      integrating: 'Integrating the result with the latest base...',
      gating: (index: number, total: number) => `Running check ${index} of ${total} on the integrated result`,
      keepWorktree: 'Do not change the local workspace until the approval finishes.',
      progressUnavailable: 'Cannot read the approval progress right now. Retrying...',
      interrupted: 'The last approval stopped before it finished (Studio may have restarted). The base may already include this result; check it before approving again.',
      failedAt: (time: string) => `The last approval, started ${time}, did not finish:`,
      couldNotRun: (reason: string) => `could not run: ${reason}`,
    },
    changedFiles: 'Changed files',
    verification: 'Verification result',
    verificationPassed: 'Passed',
    baselineMissing: 'Not recorded',
    actionFailed: 'Could not complete the action. The original error is available below.',
    revertGuidance: 'Run the command below in a terminal to revert only this merge and keep later commits; replace <merge-commit> with the Merged commit shown above.',
    verificationFailed: 'Failed',
    noGates: 'No gate records',
    verificationNotReturned: 'Not returned',
    verificationNotReturnedHint: 'The response did not include check results.',
    outcome: {
      title: 'What was completed and what remains',
      completed: 'Completed',
      incomplete: 'Incomplete or needs checking',
      itemCount: (n: number) => String(n),
      expand: (n: number) => 'Show all (' + n + ' items)',
      collapse: 'Show fewer',
      originals: 'Original records',
      noCompleted: 'No completed items recorded.',
      noIncomplete: 'No unfinished items recorded.',
      evidencePending: 'Acceptance checks are still being read.',
      translating: (count: number) => `Translating ${count} ${count === 1 ? 'item' : 'items'} written in Chinese.`,
      translationUnavailable: 'Translation is not available right now, so some items are shown as written.',
      evidenceUnavailable: 'Acceptance check records are unavailable.',
      untitled: 'Untitled task',
      files: 'Related files',
      commands: 'Verification commands',
      automatedCheck: 'the automated check',
      fileCount: (count: number) => count === 1 ? '1 file changed' : count + ' files changed',
      direct: (done: number, pending: number) => done + ' complete, ' + pending + ' to finish or check.',
      friendly: (pending: number): string => pending ? 'Start with the items still to finish or check.' : 'Review the results below when you are ready.',
      strict: 'Acceptance items require a recorded passing check.',
      running: 'The run is in progress.',
      ready: 'The run is ready for sign-off.',
      paused: 'The run is paused.',
      waiting: 'The run is waiting for your input.',
      stopped: 'The run stopped after a failure.',
      superseded: 'A newer run took over.',
      merged: 'The run is complete.',
      taskFailed: 'The task failed',
      taskPending: 'Still to do',
      taskRunning: 'Still running',
      taskWaiting: 'Waiting for input',
      taskSkipped: 'Skipped',
      checkFailed: 'The check failed',
      checkEnvironmentError: 'Checks could not run',
      filesOnly: 'Related files changed. An automated check still needs to run.',
      boundNotRun: 'The selected check has yet to run.',
      unlinked: 'Still needs a check or manual review.',
    },
    dirtyWorktree: {
      title: 'Uncommitted changes in the project, nothing was merged',
      explain: 'Merging updates files in the project folder and could overwrite these changes, so nothing was touched. Stash them and merge (restore with one click afterwards), or commit or stash them yourself and click Approve & merge again.',
      modifiedTag: 'Modified',
      untrackedTag: 'New file',
      batonConfigTag: 'VibeBaton config',
      moreFiles: (count: number) => `and ${count} more file(s)`,
      showAll: 'Show all files',
      stashAndMerge: 'Stash local changes & merge',
      stashHint: 'Your local edits will be safely tucked away (not deleted), and you can restore them with one click after merging.',
      manualCommandLabel: 'Or run in your terminal:',
      copyCommand: 'Copy command',
      copied: 'Copied',
      stashedNotice: (count: number) => `Your ${count} local file(s) were safely stashed before merging and were not lost.`,
      restoreStash: 'Restore stashed changes',
      restoringStash: 'Restoring...',
      stashRestored: 'Your stashed local changes have been restored to the workspace.',
      stashConflict: 'Some restored files conflicted with the merged code. Your stash is still preserved in Git; check these files:',
      stashNotFound: 'The saved stash entry was already restored or removed.',
    },
  },
  revision: {
    title: 'Request changes',
    note: 'Describe the changes',
    placeholder: 'What should change?',
    submit: 'Start revision',
    submitting: 'Starting revision...',
    required: 'Describe the requested changes.',
    created: 'Revision started.',
    context: 'Previous failure context',
    parent: 'Previous run',
    child: 'Revision run',
    inheritedWorkflow: 'The revision uses the previous run\'s workflow and team; the server checks their readiness again.',
  },
  rollback: {
    title: 'Roll back changes',
    mode: 'Choose what to restore',
    revertRevision: 'Undo latest revision',
    abandonAll: 'Abandon all revisions',
    undo: 'Undo merged changes',
    serverChecksHead: 'If the base branch has newer commits after the merge, nothing is undone and a manual revert command is shown instead.',
    confirm: 'Confirm rollback',
    cancel: 'Cancel',
    working: 'Rolling back...',
    restored: 'Restored to commit',
    paused: 'The run is paused after rollback. Resume it or replan the blueprint.',
    moved: 'The base branch has newer commits after this merge, so it cannot be undone automatically.',
  },
  drift: {
    title: 'The base branch changed',
    description: 'The result will be integrated with the current base and its checks rerun before merge.',
    conflict: 'The conflict was found in an isolated worktree; your project folder was not changed. Resolve the conflicts in the files below, then try again.',
    gateFailed: 'After integrating with the latest base, the checks below failed.',
    baseMoved: 'The base changed during approval. Retry to check the latest commit.',
    branchMoved: 'The run changed during approval. Refresh it before trying again.',
    dirty: 'Commit or stash workspace changes before approval.',
  },
  session: {
    loading: 'Loading session...',
    loadFailed: 'Could not load the session.',
    saveFailed: 'Could not save the session. Retry before continuing.',
    retrySave: 'Retry saving',
    unsavedDraft: 'This tab has unsaved blueprint edits for this project.',
    restoreDraft: 'Restore blueprint draft',
    reset: 'Start a new session',
    resetConfirm: 'Discard the saved draft and start a new session? This does not stop an existing run.',
    cancel: 'Cancel',
    confirmReset: 'Discard and reset',
    draftTitle: 'Blueprint draft',
    resetFailed: 'Could not reset the session. Try again.',
  },
  errors: {
    RUN_SUPERSEDED: 'This run has been replaced by a newer run.',
    RUN_STALE: 'The run changed. Refresh its status and try again.',
    RUN_BUSY: 'The run is busy. Wait for the current operation to finish.',
    STOP_PENDING: 'The stop is still settling. Retry after the work stops.',
    INTEGRATION_CONFLICT: 'The result conflicts with the current base.',
    GATE_FAILED: 'An integration check failed.',
    GATE_EXECUTION_FAILED: 'An integration check could not run.',
    INVALID_GATES: 'The configured checks could not be read.',
    BASE_MOVED: 'The base changed during approval. Retry approval.',
    BASE_CHECKED_OUT: 'The base branch is checked out in another worktree.',
    DIRTY_WORKTREE: 'Commit or stash workspace changes first.',
    MERGE_NOT_HEAD: 'The base has advanced beyond this merge. Review the revert guidance.',
    LAUNCH_KEY_CONFLICT: 'This launch request belongs to another run.',
    LAUNCH_FAILED: 'The build could not be started.',
    REVISION_FAILED: 'The revision could not be started.',
    INTEGRATION_FAILED: 'The result could not be integrated.',
    GIT_ERROR: 'The Git operation failed.',
    LAUNCH_PREFLIGHT: 'The selected workflow is no longer ready.',
    READINESS_UNAVAILABLE: 'Provider readiness could not be checked.',
    SESSION_IO_ERROR: 'The session could not be read or saved.',
    BRAINSTORM_SESSION_CHANGED: 'The session changed during this turn. Reload it before retrying.',
    unknown: 'The operation failed. Review the details and try again.',
  },
  readiness: {
    ready: 'Ready',
    partial: 'Partly ready',
    blocked: 'Cannot build yet',
    checking: 'Checking...',
    checkingHint: 'Checking your project folder and coding tools...',
    refresh: 'Check again',
    panelTitle: 'Workspace & tools',
    hide: 'Hide',
    done: 'Done',
    noGit: 'Version history is off for this folder',
    noCommits: 'This project has no first save point yet',
    noTeam: 'No coding tool is ready',
    toolsUnavailable: 'Not ready: {tools}',
    checkFailed: 'The folder and tools could not be checked',
    launchBlocked: 'The build cannot start yet: {reason}',
    openSetup: 'Open workspace & tools',
  },
};

type StringShape<T> = T extends string ? string
  : T extends (...args: never[]) => string ? T
  : { [K in keyof T]: StringShape<T[K]> };
export type GuidedM3Messages = StringShape<typeof GUIDED_M3_EN>;
const GUIDED_M3_ZH: GuidedM3Messages = {
  stepper: {
    aria: '引导进度',
    setup: '工作区',
    blueprint: '蓝图',
    build: '施工',
    signoff: '验收',
    current: '当前步骤',
    completed: '已完成步骤',
  },
  cliSummary: {
    title: '编程工具',
    ready: '已就绪',
    needsSignIn: '需要登录',
    missing: '未安装',
    prerequisite: '缺少前置依赖',
    scan: '扫描工具',
    scanning: '正在扫描工具……',
    rescan: '重新扫描',
    details: '查看工具详情',
    hideDetails: '收起工具详情',
    empty: '尚未找到编程工具。',
  },
  installConfirm: {
    title: '安装编程工具？',
    description: '将在本机运行下面这条命令。装好后一般还要点「登录」完成授权。',
    command: '安装命令',
    confirm: '安装',
    cancel: '取消',
    installing: '正在安装……',
    success: '安装已完成，请重新扫描以检查状态。',
    failed: '安装失败。',
  },
  signin: {
    title: '登录后继续',
    description: '在打开的窗口中完成登录，然后重新扫描。',
    action: '打开登录',
    opening: '正在打开登录……',
    highlight: '此工具需要登录。',
    failed: '无法打开登录窗口。',
  },
  l0Model: {
    label: '架构模型',
    auto: '自动选择',
    selected: '已选模型',
    unavailable: '没有找到就绪模型。',
    loading: '正在加载模型……',
    failed: '无法加载模型。',
    retry: '重新加载模型',
    change: '切换模型',
    recommended: '推荐',
    toolNotReady: '工具未就绪',
  },
  brainstorm: {
    respondingModel: '实际回复模型',
    requestedModel: '请求的模型',
    modelUnknown: '未报告模型',
    offlineGuard: '模型这次没有回复，蓝图保持上一轮的内容。',
    retry: '重试',
    retrying: '正在重试……',
    preservedDraft: '当前草稿已保留。',
    stale: '本轮进行期间会话发生变化，请重新加载后再试。',
    workspaceChanged: '工作区已切换。请重新打开原项目后再发送。',
    reload: '重新加载会话',
  },
  launch: {
    title: '准备开始施工',
    upgrades: {
      title: '有更新的型号',
      unverified: '未经本机验证',
      effort: '思考强度',
      samePrice: '价格不变',
      noPrice: '暂无价格',
      rates: '输入 / 输出 / 缓存输入（美元每百万词元）',
      all: '全部更换',
      choose: '逐个选择',
      apply: '更换选中型号',
      skip: '这次不换',
      dismiss: '不再提醒',
      queryFailed: '查询新型号失败，仍可发车。',
      dismissFailed: '保存提醒偏好失败。',
      projectFailed: '更新项目型号失败。',
      projectSkipped: '已跳过项目型号',
      sceneFailed: '场景保存失败，已写入的项目更改仍然生效。',
    },
    action: '核对并启动',
    launching: '正在启动施工……',
    retry: '重试启动',
    confirm: '确认并启动',
    blocked: '请先完成蓝图并选择已就绪的团队。',
    uncertain: '启动状态未确认，请重试同一请求。',
    preflightFailed: '所选团队已不再就绪，请检查可用选项。',
    notReadyTitle: '部分角色无法启动',
    notReady: {
      notInstalled: (tool, role) => `${role} 的 ${tool} 未安装`,
      notAuthenticated: (tool, role, command) => `${role} 的 ${tool} 未登录：在终端运行 \`${command}\``,
      notAuthenticatedPrompt: (tool, role, command) => `${role} 的 ${tool} 未登录：运行 \`${command}\` 并按提示登录`,
      missingKey: (tool, role, key) => `${role} 的 ${tool} 缺少密钥：检查 ${key}`,
      unknown: (tool, role) => `${role} 的 ${tool} 不可用，请运行 \`baton doctor\` 检查`,
    },
    fallbackTitle: '已使用备用模型',
    fallbackOnly: (role, provider, fallback) => `${role} 的主工具 ${provider} 未就绪，本次运行改用备用 ${fallback}。`,
    activeRun: '已有施工正在进行。',
    flowLean: '精简流程：跳过规划，直接施工与审查，测试和验收照常。',
    flowFull: '完整流程：先做规划，再施工和审查。',
    flowFullSmall: '完整流程：先规划再施工。小项目精简拆解并省去逐项审校，测试与终验照常。',
    flowWhy: {
      size_not_small: '精简流程仅适用于小型项目。',
      panel_mode: '开启专家小组时不可使用精简流程。',
      no_verification_command: '精简流程要求文档包含可执行的检查命令。',
      lean_flow_off: '本次运行已关闭精简流程。',
    },
    flowChecking: '正在确定运行流程…',
    flowInherited: '修订沿用上一次运行的流程设置。',
    leanSwitch: '使用精简流程',
    pauseAfterPlan: '规划完成后暂停',
    pauseAfterPlanHint: '规划完成后暂停，以便调整各任务模型后再启动施工。',
    thisRunOnly: '仅本次运行',
    projectDefault: '项目默认',
    approvalPolicy: '审批策略',
    confirmTitle: '确认运行配置',
    confirmDocument: '文档',
    untitled: '未命名文档',
    confirmTeam: '团队',
    confirmMode: '执行方式',
    modePanel: '先专家小组，再自动施工',
    confirmFlow: '流程',
    confirmBudget: '预算档位',
    budgetLoading: '正在读取……',
    budgetUnavailable: '无法读取项目预算。',
    changeBudget: '去项目配置修改',
    lineupByBudget: (budget) => `阵容按「${budget}」档推荐`,
    lineupCustomBudget: '手动调整的阵容，不随预算档位变化',
    missingSections: '文档缺少以下章节：{sections}。仍可启动施工。',
    back: '返回',
    bindingsTitle: '验收检查绑定',
    bindingsNote: '指定每条验收条件对应的检查命令，留空则改为人工核查。',
    bindingsLoading: '架构模型正在为验收条件匹配检查命令…',
    bindingsUnavailable: '未能获取自动建议，可直接启动或手动勾选命令。',
    bindingsNone: '文档中无编号验收条件或可执行检查命令。',
    bindingsClear: '清空',
    bindingsNoBinding: '无绑定，由人工核查',
    defaultLineupNotice: '当前项目尚未配置独立阵容，将使用默认阵容',
    defaultLineupOpenConfig: '去项目配置',
  },
  lineup: {
    title: '团队阵容',
    firstUse: {
      title: '推荐阵容',
      accept: '使用推荐阵容',
      manual: '我自己配置',
      saving: '正在保存阵容……',
      failed: '保存阵容失败，请重试。',
      blocked: '请回上一步接受推荐阵容，或在这里修改一个角色。',
      autoTeamHint: '请先在引导里确认阵容。',
      newModel: '有新型号',
    },
    description: '配置本次运行各角色的工具、模型与思考强度（长期复用请在「设置 → 本机数据」保存）。',
    leanNote: '精简流程仅使用以下两个角色；如需调整其他角色，请先关闭精简流程。',
    open: '调整团队',
    close: '关闭团队阵容',
    role: '角色',
    provider: '工具',
    channel: '渠道',
    model: '模型',
    effort: '思考强度',
    defaultModel: '工具默认',
    preset: '工作流预设',
    useRecommendation: '使用推荐团队',
    save: '应用团队',
    cancel: '取消',
    unavailable: '此选项尚未就绪。',
    missing: '没有可用的完整团队。',
    changed: '团队已更新。',
    sceneMode: {
      domains: {
        backend: '后端',
        frontend: '前端',
        copy: '文案',
      },
      scenes: {
        backend_core: '后端核心',
        backend_bulk: '后端批量',
        frontend_core: '前端核心',
        frontend_bulk: '前端批量',
        copy_core: '文案核心',
        copy_bulk: '文案批量',
      },
      slots: {
        review: '审核',
        execute: '执行',
      },
      sceneColumn: '任务类型',
      useLineup: '沿用阵容',
      offer: {
        title: '开启任务分工？',
        intro: (models: number, families: number) =>
          `检测到 ${families} 家厂商共 ${models} 个可用模型，开启后将按任务类型自动分配执行与审核模型。`,
        fallback: '分工模型不可用时，自动回退至阵容中对应角色的模型。',
        ranking: (date: string) => `部分推荐位已按 ${date} 的 Arena 榜单自动补位。`,
        where: (settingsName: string, section: string, group: string) =>
          `之后可在「${settingsName} > ${section} > ${group}」中随时开关或调整。`,
        turnOn: '开启',
        keepOff: '保持关闭',
        saveFailed: '保存失败，请重试。',
      },
      launchLine: '任务分工已开启：执行和逐任务审核按任务类型分配，不可用时切回阵容。',
      launchAdjust: '调整',
      settings: {
        switchLabel: '任务分工',
        switchDescription: '按任务类型分配执行和逐任务审核模型，不可用时改用阵容。',
        model: '模型',
        effort: '思考强度',
        cellLabel: (scene: string, slot: string, field: string) => `${scene}的${slot}${field}`,
        fallbackNote: (core: string, bulk: string, review: string) =>
          `未单独指定或模型不可用时按阵容兜底：核心执行用「${core}」，批量执行用「${bulk}」，审核用「${review}」。`,
        coreReviewNote: '核心任务的审核设为「沿用阵容」时不做逐任务审核，由里程碑评审把关。',
        dropped: (scene: string, slot: string, target: string) =>
          `${scene}（${slot}）：${target} 暂不可用，已改用阵容。`,
        adjusted: (scene: string, slot: string, before: string, after: string) =>
          `${scene}（${slot}）：${before} 已调整为 ${after}（原设置不受支持）。`,
        restore: '恢复推荐分工',
      },
    },
  },
  recommendation: {
    title: '推荐方案',
    fallback: '已选择备用方案',
    size: '项目规模',
    small: '小型',
    medium: '中型',
    large: '大型',
    sizeWords: { small: '小型', medium: '中型', large: '大型' },
    unknownSize: '未指定规模',
    unknownReason: '请检查推荐的工作流和团队。',
    mode: '工作流',
    interactive: '交互模式',
    overnight: '自动施工',
    panel: '专家小组',
    panelHelp: '施工前由多个模型从不同维度审阅计划，结果更稳妥，但耗时更长、消耗更多额度。',
    panelUnavailable: '暂不可用：',
    panelPartial: '部分专家未就绪（{names}），开启后将由其余专家审阅。',
    panelMembers: '本次运行的专家：',
    panelRanking: '按 Arena 排行榜 {date} 的排名选出（数据来自 Arena，CC BY 4.0）。',
    panelCustom: '当前为手动配置的专家阵容。',
    panelEdit: '调整专家',
    panelEditNote: '为各审阅维度配置工具、模型与思考强度（审阅维度固定不变）。',
    panelSameModel: '专家成员不能全部使用同一模型，请至少为一名专家更换模型。',
    panelReset: '恢复推荐专家',
    panelAutoTeam: '下次自动组队',
    panelAutoTeamHint: '默认自动组队（本次手动调整始终优先），关闭后下次沿用上次配置。',
    panelSaveReminder: '仅用于本次运行，启动后会自动记住，下次可一键恢复。',
    panelRestoreLast: '恢复上次手动配置',
    crossReviewHelp: '各专家先互审报告并附证据提出支持或质疑，再交由汇总模型裁决。',
    panelPerspectives: { 'UX & Copy': '体验与文案', 'Visual & Structure': '视觉与结构', 'Source & Safety': '事实与严谨性' } as Record<string, string>,
    substitutions: '供应方替换',
    previousTeam: '已保留原团队',
    sizeChanged: '项目规模已变化',
    headlines: {
      small_eco: '评估为{size}项目，建议使用精简团队自动施工。',
      medium_relay: '评估为{size}项目，建议使用下方团队自动施工。',
      large_panel: '评估为{size}项目，建议先由专家小组审阅计划，再由下方团队自动施工。',
      large_relay: '评估为{size}项目，建议直接自动施工（专家小组尚未完全就绪）。',
      custom_lineup_kept: '评估为{size}项目，将按手动配置的团队自动施工。',
      no_lineup: '暂无就绪团队，请先在「工作区」配置编程工具。',
    },
    reasons: {
      size_from_model: '架构模型评估为{size}项目。',
      size_estimated: '根据蓝图内容评估为{size}项目。',
      size_defaulted_to_medium: '未指定项目规模，默认按中型处理。',
      small_eco: '规划与审校使用高阶模型，编码执行使用更快速、经济的模型。',
      medium_relay: '规划、施工和里程碑审校由各自的角色负责。',
      large_panel: '所有专家都已就绪，可以先审阅计划。',
      large_relay: '战术规划角色先拆解任务，执行和里程碑审校角色再接力。',
      effort_adjusted: '已保存阵容中的部分思考强度不受当前工具支持，已自动调整为兼容档位。',
      custom_lineup_kept: '已保留手动调整的团队配置。',
      eco_model_unavailable: '无就绪的轻量模型，已切换为常规团队。',
      provider_substituted: '部分工具未就绪，已自动替换为可用工具。',
      no_ready_provider: '暂无就绪工具，请在「工作区」配置编程工具或 API 密钥。',
      lineup_unavailable: '无法组建完整的就绪团队。',
      synthesizer_not_configured: '专家小组未配置汇总模型。',
      synthesizer_provider_unavailable: '专家小组汇总工具未就绪。',
      synthesizer_credentials_missing: '专家小组的汇总工具缺少接口密钥。',
      panelist_unavailable: '专家小组无就绪成员。',
      panel_needs_two_models: '专家小组至少需要两个不同模型，目前仅有一个可用。',
      panelist_not_ready: '以下专家未就绪：{names}。',
    },
  },
  workflowSwitch: {
    label: '工作流',
    switchToPanel: '改用专家小组',
    switchToOvernight: '改用自动施工',
    switchToInteractive: '改用交互模式',
    switchAction: '切换工作流',
    dismiss: '保持当前',
    panel: '专家小组',
    overnight: '自动施工',
    interactive: '交互模式',
    disabled: '专家小组暂不可用。',
    changed: '工作流已更新。',
  },
  humanGate: {
    title: '需要决策',
    description: '继续之前，请检查当前决策。',
    task: '任务',
    run: '运行',
    note: '决策说明',
    approve: '通过',
    reject: '提出修改',
    submit: '提交决策',
    submitting: '正在提交……',
    close: '关闭',
    stale: '此决策已不可用，请刷新运行状态。',
    failed: '无法提交决策。',
  },
  failed: {
    title: '施工失败',
    description: '查看失败详情，决定如何继续。',
    details: '失败详情',
    noDetails: '未上报失败详情。',
    retry: '重试失败任务',
    replan: '停止并重新规划',
    stopping: '正在停止…',
    replanHint: '停止运行后，结合失败上下文修改蓝图。',
    decisionTitle: (shortId: string) => `运行 ${shortId} 已失败，需人工决策`,
    retryHint: '重置失败任务与里程碑的重试次数并重跑，已通过部分保持不变。',
    later: '稍后处理',
  },
  diagnosis: {
    title: '失败诊断',
    failedTask: '失败任务',
    moreTasks: (count: number) => `另有 ${count} 个`,
    attempts: '尝试次数',
    modelTime: '模型用时',
    lastExitCode: '最后门禁退出码',
    notRecorded: '未记录',
    loading: '正在读取诊断……',
    loadFailed: '无法读取诊断。',
    none: '尚未诊断。',
    running: '正在诊断失败原因…',
    starting: '正在发起诊断……',
    failedStatus: '诊断未完成。',
    skipped: '本次失败未执行诊断。',
    superseded: '该诊断属于较早的失败记录，仅供查看。',
    reasons: {
      read_only_violation: '模型试图修改文件，结果已作废。',
      isolation_error: '无法准备仓库的只读副本。',
      provider_error: '模型调用失败。',
      invalid_output: '无法读取模型的回复。',
      interrupted: '诊断在返回结果前中断。',
      limit_reached: '运行已达到用量上限。',
      disabled: '本项目关闭了自动诊断。',
      no_read_only_target: '当前配置的模型均不支持只读模式。',
    },
    categories: {
      transient: '疑似偶发',
      deterministic: '稳定复现',
      undetermined: '原因不明',
    },
    caveat: '模型分析，可能有误',
    analysisBy: (model: string) => `分析模型：${model}`,
    diagnose: '发起模型诊断',
    rediagnose: '重新诊断',
    viewFull: '查看完整诊断与追问',
    retryWithNote: '带说明重试',
    retryWithScope: (count: number) => `将 ${count} 个文件加入白名单并重试`,
    retryWithTimeout: (seconds: number) => `将门禁超时延长至 ${seconds} 秒并重试`,
    confirm: {
      title: '重试前确认',
      task: '任务',
      addPaths: '加入白名单的文件',
      timeout: '新的门禁超时',
      timeoutValue: (from: number, to: number) => `每次门禁最长从 ${from} 秒延长到 ${to} 秒`,
      note: '附给执行模型的说明',
      noteFromDiagnosis: '由诊断生成，经确认后附加。',
      noteFromYou: '人工撰写。',
      noNote: '不附加说明。',
      recorded: '本次操作将记入历史，重试后会重新执行门禁检查。',
      submit: '确认并重试',
      cancel: '取消',
      working: '正在重试…',
    },
    dialog: {
      title: (shortId: string) => `运行 ${shortId} 的失败诊断`,
      factsTitle: '运行记录（系统记录，非模型推断）',
      analysisTitle: '模型分析',
      chatTitle: '追问',
      modelChoice: '诊断模型',
      readOnly: '追问为只读模式，不会改动仓库。如需重试或调整，请关闭弹窗后在外层确认。',
      avoidsFailedModel: '诊断模型与失败时的执行模型不同',
      sameAsFailedModel: '诊断模型与失败执行模型相同，可能存在相同盲点',
      rediagnose: '用所选模型重新诊断',
      noReport: '暂无诊断报告。',
      question: '追问内容',
      send: '发送',
      sending: '正在发送……',
      chatUnavailable: '当前诊断完成后才能追问。',
      modelLabel: '模型',
    },
    facts: {
      status: '运行状态',
      mode: '模式',
      startedAt: '开始时间',
      finishedAt: '结束时间',
      earlierRetries: '此前重试次数',
      task: '任务',
      exitCodes: '门禁退出码',
      verifyCmd: '验证命令',
      allowedPaths: '白名单',
      anyPath: '不限制',
      outOfScope: '白名单外的失败测试',
      none: '无',
      lastError: '最后错误',
      calls: '模型调用',
      gateOutput: '最后一次门禁输出',
    },
    errors: {
      RUN_NOT_FAILED: '运行已不在失败状态，请刷新查看最新情况。',
      DIAGNOSIS_IN_PROGRESS: '本次运行已有诊断正在进行。',
      DIAGNOSIS_STALE: '当前诊断已过期，已自动刷新最新结果，请重新选择或直接重试。',
      RUN_LIMIT_REACHED: '运行已达用量上限，未调用模型。',
      NO_READ_ONLY_TARGET: '无支持只读诊断的就绪模型。',
      PROVIDER_ERROR: '模型调用失败，请重试或切换模型。',
      UNKNOWN_DIAGNOSIS: '该诊断尚未完成或已不存在，请刷新诊断状态。',
      RUN_BUSY: '当前运行正忙，或本仓库存在其他进行中的运行，请等待结束后重试。',
    },
    requestRejected: (detail: string) => `服务端拒绝了请求：${detail}`,
  },
  signOff: {
    title: '检查并验收',
    baseBranch: '基准分支',
    baseSha: '启动时基准提交',
    startSha: '本次起始提交',
    resultSha: '本次结果提交',
    currentBaseSha: '当前基准提交',
    mergedSha: '合并提交',
    parentRun: '上一次运行',
    currentRun: '当前运行',
    approve: '验收并合并',
    merging: '正在合并……',
    merged: '改动已合并。',
    reintegrated: '改动已与更新后的基准整合，并已合并。',
    gateFailed: '未执行合并，基准分支保持不变。',
    conflict: '改动与当前基准存在冲突。',
    background: {
      progressLabel: '批准进度',
      integrating: '正在将结果集成至最新基准分支…',
      gating: (index, total) => `正在执行集成后检查（${index}/${total}）`,
      keepWorktree: '批准完成前，请不要修改本地工作区。',
      progressUnavailable: '暂时无法读取批准进度，正在重试…',
      interrupted: '上次合并意外中断，基准分支可能已包含部分改动，请核对后再重新批准。',
      failedAt: (time) => `上次批准（${time} 发起）未完成：`,
      couldNotRun: (reason) => `无法运行：${reason}`,
    },
    changedFiles: '改动文件',
    verification: '验证结果',
    verificationPassed: '通过',
    baselineMissing: '未记录基准提交',
    actionFailed: '操作未能完成，可展开查看错误原文。',
    revertGuidance: '可在终端运行以下命令撤销本次合并（保留后续提交），注意将 <merge-commit> 替换为上方的合并提交。',
    verificationFailed: '失败',
    noGates: '无门禁记录',
    verificationNotReturned: '未返回',
    verificationNotReturnedHint: '响应未返回检查结果。',
    outcome: {
      title: '本次完成与未完成',
      completed: '已完成',
      incomplete: '未完成（待确认）',
      itemCount: (n) => n + ' 项',
      expand: (n) => '展开全部（共 ' + n + ' 项）',
      collapse: '收起',
      originals: '查看原始记录',
      noCompleted: '暂未记录已完成事项。',
      noIncomplete: '暂未记录未完成事项。',
      evidencePending: '正在读取验收检查记录。',
      translating: (count: number) => `正在翻译 ${count} 条英文记录。`,
      translationUnavailable: '暂时无法翻译，部分条目显示英文原文。',
      evidenceUnavailable: '目前无法读取验收检查记录。',
      untitled: '未命名任务',
      files: '相关文件',
      commands: '验证命令',
      automatedCheck: '自动检查',
      fileCount: (count) => '改动 ' + count + ' 个文件',
      direct: (done, pending) => '已完成 ' + done + ' 项，另有 ' + pending + ' 项待完成或核对。',
      friendly: (pending) => pending ? '建议优先查看待完成或待核对事项。' : '可查看下方记录了解本次交付详情。',
      strict: '验收条件以有记录的通过结果为准。',
      running: '本次运行正在进行。',
      ready: '本次运行等待最终验收。',
      paused: '本次运行已暂停。',
      waiting: '本次运行等待人工处理。',
      stopped: '本次运行遇到问题后停止。',
      superseded: '后续运行已接替本次运行。',
      merged: '本次运行已结束。',
      taskFailed: '任务执行失败',
      taskPending: '尚未完成',
      taskRunning: '仍在执行',
      taskWaiting: '等待人工处理',
      taskSkipped: '本次跳过',
      checkFailed: '检查未通过',
      checkEnvironmentError: '检查无法运行',
      filesOnly: '已修改相关文件，尚未运行自动检查命令。',
      boundNotRun: '已绑定的检查命令尚未运行。',
      unlinked: '还需要检查命令或人工核对。',
    },
    dirtyWorktree: {
      title: '工作区存在未提交改动，已中止合并',
      explain: '工作区有未提交改动，为避免覆盖已中止合并。可先暂存并合并（事后可一键恢复），或手动处理后重试。',
      modifiedTag: '已修改',
      untrackedTag: '新文件',
      batonConfigTag: 'VibeBaton 配置',
      moreFiles: (count) => `以及另外 ${count} 个文件`,
      showAll: '展开全部文件',
      stashAndMerge: '暂存本地改动并继续合并',
      stashHint: '本地改动将暂存至 Git Stash，合并后可一键恢复。',
      manualCommandLabel: '或在终端手动运行：',
      copyCommand: '复制命令',
      copied: '已复制',
      stashedNotice: (count) => `合并前已暂存 ${count} 个本地文件。`,
      restoreStash: '恢复暂存改动',
      restoringStash: '正在恢复…',
      stashRestored: '已将暂存的本地改动恢复至工作区。',
      stashConflict: '恢复暂存时部分文件与合并代码冲突，暂存记录仍保留在 Git 中，请检查以下文件：',
      stashNotFound: '该暂存记录已被恢复或清理。',
    },
  },
  revision: {
    title: '提出修改',
    note: '描述需要修改的内容',
    placeholder: '需要修改什么？',
    submit: '开始修改',
    submitting: '正在开始修改……',
    required: '请描述需要修改的内容。',
    created: '修改任务已启动。',
    context: '之前的失败上下文',
    parent: '上一次运行',
    child: '修改后的运行',
    inheritedWorkflow: '修订沿用上一次运行的工作流和团队，服务端会再次检查其就绪状态。',
  },
  rollback: {
    title: '回退改动',
    mode: '选择恢复范围',
    revertRevision: '撤销最近一次修改',
    abandonAll: '放弃全部修改',
    undo: '撤销已合并改动',
    serverChecksHead: '若基准分支已有新提交，将取消自动撤销并给出手动命令。',
    confirm: '确认回退',
    cancel: '取消',
    working: '正在回退……',
    restored: '已恢复到提交',
    paused: '回退后运行已暂停，可以继续运行或重新规划蓝图。',
    moved: '合并后基准分支已有新提交，无法自动撤销。',
  },
  drift: {
    title: '基准分支发生变化',
    description: '合并前将改动与当前基准整合，并重新运行检查。',
    conflict: '在隔离工作树中检测到冲突（未改动项目目录），请解决以下文件冲突后重试。',
    gateFailed: '与最新基准整合后，以下检查未通过。',
    baseMoved: '验收期间基准分支发生变化，请重试以检查最新提交。',
    branchMoved: '验收期间运行发生变化，请刷新后重试。',
    dirty: '验收前请提交或暂存工作区改动。',
  },
  session: {
    loading: '正在加载会话……',
    loadFailed: '无法加载会话。',
    saveFailed: '无法保存会话，请重试后再继续。',
    retrySave: '重试保存',
    unsavedDraft: '此标签页保留了该项目尚未保存的蓝图编辑。',
    restoreDraft: '恢复蓝图草稿',
    reset: '开始新会话',
    resetConfirm: '丢弃已保存草稿并开始新会话？已有运行不会因此停止。',
    cancel: '取消',
    confirmReset: '丢弃并重置',
    draftTitle: '蓝图草稿',
    resetFailed: '重置会话失败，请重试。',
  },
  errors: {
    RUN_SUPERSEDED: '此运行已被新的运行替代。',
    RUN_STALE: '运行状态已变化，请刷新后重试。',
    RUN_BUSY: '运行正忙，请等待当前操作完成。',
    STOP_PENDING: '停止请求仍在处理中，请等待任务停止后重试。',
    INTEGRATION_CONFLICT: '结果与当前基准存在冲突。',
    GATE_FAILED: '整合后的检查失败。',
    GATE_EXECUTION_FAILED: '整合后的检查无法运行。',
    INVALID_GATES: '无法读取已配置的检查。',
    BASE_MOVED: '验收期间基准发生变化，请重新验收。',
    BASE_CHECKED_OUT: '基准分支已在其他工作树中检出。',
    DIRTY_WORKTREE: '请先提交或暂存工作区改动。',
    MERGE_NOT_HEAD: '基准分支已有后续提交，请查看撤销建议。',
    LAUNCH_KEY_CONFLICT: '此启动请求属于另一次运行。',
    LAUNCH_FAILED: '无法启动施工。',
    REVISION_FAILED: '无法启动修改任务。',
    INTEGRATION_FAILED: '无法整合运行结果。',
    GIT_ERROR: '版本控制操作失败。',
    LAUNCH_PREFLIGHT: '所选工作流已不再就绪。',
    READINESS_UNAVAILABLE: '无法检查供应方是否就绪。',
    SESSION_IO_ERROR: '无法读取或保存会话。',
    BRAINSTORM_SESSION_CHANGED: '本轮进行期间会话发生变化，请重新加载后再试。',
    unknown: '操作失败，请查看详情后重试。',
  },
  readiness: {
    ready: '已就绪',
    partial: '部分可用',
    blocked: '暂不可施工',
    checking: '正在检查…',
    checkingHint: '正在检查项目文件夹和编程工具…',
    refresh: '重新检查',
    panelTitle: '工作区与工具',
    hide: '收起',
    done: '完成',
    noGit: '当前目录未初始化 Git 仓库',
    noCommits: '当前仓库尚无初始提交',
    noTeam: '暂无就绪的编程工具',
    toolsUnavailable: '未就绪：{tools}',
    checkFailed: '无法检查文件夹和工具',
    launchBlocked: '暂无法启动施工：{reason}',
    openSetup: '打开工作区与工具',
  },
};

type CredentialKey = 'GEMINI_API_KEY' | 'DEEPSEEK_API_KEY' | 'OPENAI_API_KEY' | 'OPENCODE_API_KEY' | 'ANTHROPIC_API_KEY'
  | 'CLAUDE_CODE_OAUTH_TOKEN' | 'VIBEBATON_ASSISTANT_API_KEY';

/** The refusals of `PUT /api/runs/{id}/node-models` that the node model editor explains. */
export type NodeModelErrorCode = 'NODE_NOT_EDITABLE' | 'RUN_STALE' | 'RUN_SUPERSEDED' | 'PROVIDER_NOT_READY'
  | 'unknown_provider' | 'http_provider_cannot_edit' | 'invalid_model' | 'invalid_request';

export const ATTENTION_TITLE_KEYS = {
  waiting_human: 'waitingHuman',
  ready_for_final_gate: 'readyForFinalGate',
  failed: 'failed',
  paused: 'paused',
  long_cooldown: 'longCooldown',
} as const satisfies Record<AttentionCategory, string>;

type AttentionTitleKey = (typeof ATTENTION_TITLE_KEYS)[AttentionCategory];

const APPROVAL_POLICY_EN = {
  projectTitle: 'Default approval policy',
  runTitle: 'Run approval policy',
  currentPreset: 'Selected preset',
  presets: {
    step_by_step: 'Step by step',
    smart_guard: 'Smart guard',
    final_gate_only: 'Final gate only',
    custom: 'Custom',
  } satisfies Record<ApprovalPreset, string>,
  recommended: 'Recommended',
  required: 'Always on',
  gates: 'Approval gates',
  enabledGates: 'Enabled human approval gates',
  gateCount: (enabled: number, total: number) => `Enabled ${enabled} of ${total}`,
  kindLabels: {
    task_scope_amendment: 'Task scope amendment',
    milestone_amendment: 'Milestone amendment',
    milestone_signoff: 'Milestone sign-off',
    final_merge: 'Final approval before merging into main',
    merge_conflict: 'Merge conflict',
    general: 'General decision',
  } satisfies Record<ApprovalGate | Exclude<DecisionKind, 'plan_signoff'>, string>,
  hardFloor: "Always on, whatever the preset: changes stay inside each task's allowed paths (physical whitelist) and the symlink guard blocks links that escape them; the run pauses at a run limit ([limits]); Git merge conflicts and the final merge always need your decision.",
  changeForLaunch: 'Change approval policy',
  changeForRun: 'Change policy for this run',
  useProjectDefault: 'Use project default',
  useInheritedPolicy: 'Use inherited policy',
  save: 'Save approval policy',
  saved: 'Approval policy saved',
  saveFailed: 'Could not save the approval policy',
  unavailable: 'Approval policy unavailable',
  version: (version: number) => `Policy version ${version}`,
  decisionChanged: 'The decision or approval policy changed. Review the latest state and try again.',
  autoApproveSameKind: 'Auto-approve this kind for the rest of this run, including ones already waiting (project default unchanged)',
  applyPolicyAndContinue: (count: number) => `Apply new policy to ${count} ${count === 1 ? 'item' : 'items'} and continue`,
  effects: {
    task_scope_amendment: 'Send eligible scope gaps to milestone close-out for repair.',
    milestone_amendment: 'Retry repairs within the approved scope up to the review retry limit.',
    milestone_signoff: 'Record the milestone sign-off so the next milestone can start.',
    merge_conflict: 'Resolve the Git merge conflict before continuing.',
    general: 'Review the blocker and decide whether the run can continue.',
  } satisfies Record<Exclude<DecisionKind, 'plan_signoff'>, string>,
  humanApproval: 'Human approval',
  policyAutoHandled: 'Policy auto-handled',
  openDeferrals: (count: number) => `Open scope deferrals (${count})`,
  eventLabels: {
    scope_deferred: 'Scope deferred',
    scope_deferred_resolved: 'Scope deferral resolved',
    auto_approved: 'Auto-approved by policy',
    approval_policy_updated: 'Approval policy updated',
    waiting_human_decision: 'Waiting for human decision',
    milestone_signoff_recorded: 'Milestone sign-off recorded',
    scope_deferred_fix_started: 'Deferred scope repair started',
    scope_deferred_fix_finished: 'Deferred scope repair finished',
  },
};

const APPROVAL_POLICY_ZH: StringShape<typeof APPROVAL_POLICY_EN> = {
  projectTitle: '默认审批策略',
  runTitle: '本次运行审批策略',
  currentPreset: '当前档位',
  presets: {
    step_by_step: '步步确认',
    smart_guard: '智能托管',
    final_gate_only: '仅终验把关',
    custom: '自定义',
  },
  recommended: '推荐',
  required: '始终开启',
  gates: '审批关卡',
  enabledGates: '已开启的人工审批点',
  gateCount: (enabled, total) => `已开启 ${enabled}/${total} 项`,
  kindLabels: {
    task_scope_amendment: '任务范围修订',
    milestone_amendment: '里程碑范围修订',
    milestone_signoff: '里程碑签字',
    final_merge: '合入主分支前最终验收',
    merge_conflict: '合并冲突',
    general: '一般裁决',
  },
  hardFloor: '所有档位均强制生效：严守路径白名单与符号链接隔离，触及上限自动暂停，合并冲突与最终合入均需人工确认。',
  changeForLaunch: '调整审批策略',
  changeForRun: '调整本次运行的审批策略',
  useProjectDefault: '使用项目默认策略',
  useInheritedPolicy: '沿用继承策略',
  save: '保存审批策略',
  saved: '审批策略已保存',
  saveFailed: '无法保存审批策略',
  unavailable: '暂无审批策略',
  version: (version) => `策略版本 ${version}`,
  decisionChanged: '等待项或审批策略已变更。请核对最新状态后重试。',
  autoApproveSameKind: '本次运行自动放行同类审批（含当前待处理项，不影响项目默认）',
  applyPolicyAndContinue: (count) => `按新策略放行 ${count} 项并继续`,
  effects: {
    task_scope_amendment: '将范围缺口延后至里程碑收口时统一补齐。',
    milestone_amendment: '在已批准范围内继续修复，直至通过审校或达到重试上限。',
    milestone_signoff: '登记里程碑签字，允许进入下一里程碑。',
    merge_conflict: '先解决 Git 合并冲突，再继续运行。',
    general: '查看阻塞原因并决定是否继续运行。',
  },
  humanApproval: '人工批准',
  policyAutoHandled: '策略自动处理',
  openDeferrals: (count) => `待补齐的范围缺口（${count} 项）`,
  eventLabels: {
    scope_deferred: '范围缺口已延后',
    scope_deferred_resolved: '延后的范围缺口已补齐',
    auto_approved: '已按策略自动放行',
    approval_policy_updated: '审批策略已更新',
    waiting_human_decision: '等待人工裁决',
    milestone_signoff_recorded: '已登记里程碑签字',
    scope_deferred_fix_started: '开始补齐范围缺口',
    scope_deferred_fix_finished: '范围缺口补齐流程已结束',
  },
};

const SETTINGS_EN = {
  title: 'Settings',
  preferences: 'Preferences',
  notifications: 'Notifications',
  providers: 'Tools & services',
  project: 'Project',
  data: 'This device',
  device: 'This device only',
  projectDefault: 'Project default',
  theme: 'Theme',
  dark: 'Dark',
  light: 'Light',
  language: 'Language',
  motion: 'Motion',
  expression: {
    title: 'Sign-off summary style',
    reset: 'Restore defaults',
    tone: { title: 'Tone', help: 'Choose how the sign-off summary addresses you.', options: {
      direct: 'Direct (default)', friendly: 'Warm and guiding', strict: 'Strict review',
    } },
    clarity: { title: 'Technical detail', help: 'Choose how much technical detail the sign-off summary shows.', options: {
      plain: 'Simple (plain language)', balanced: 'Balanced (with key files)', technical: 'Technical (IDs and commands)',
    } },
    structure: { title: 'Layout', help: 'Choose how completed and pending items are laid out in the summary.', options: {
      bullets: 'Concise list (default)', compact: 'Compact paragraph', detailed: 'Detailed sections',
    } },
  },
  system: 'Follow system',
  full: 'Always on',
  reduced: 'Reduce motion',
  lens: 'Term Lens',
  resetWords: 'Reset',
  knownWordsHelp: 'This browser keeps the words you know in',
  knownWordsMarked: 'Terms you mark as known in an explanation are no longer marked; reset to mark them again.',
  browserStorage: 'local storage',
  permission: 'Browser notifications',
  granted: 'Allowed',
  denied: 'Blocked',
  default: 'Permission needed',
  unsupported: 'Unavailable',
  test: 'Notification channel test',
  testing: 'Testing...',
  projectChannels: 'Project channels (baton.toml)',
  deniedHelp: 'Click the site settings icon at the left of the address bar, allow notifications for this site, then come back.',
  noChannels: 'No channel is configured. Set up a webhook, Windows desktop notification or terminal bell in the repository baton.toml, then test again.',
  sent: 'Sent',
  failed: 'Failed',
  skipped: 'Skipped',
  env: 'API keys',
  envHelp: 'Only tools that call a model with an API key need one; tools you sign in to on the command line do not. Saved keys stay on this computer and their values are never shown.',
  set: 'Set',
  unset: 'Not set',
  doctor: 'Health check',
  doctorOk: 'Check passed',
  doctorFailed: 'Check failed',
  cases: 'Imported cases',
  emptyCases: 'No imported cases. Cases you import in the Lab appear here.',
  remove: 'Remove',
  version: 'Version',
  connection: 'Mode',
  workspace: 'Workspace',
  localOnly: 'Connect to a local workspace to use these controls.',
  saveCurrent: 'Save current lineup',
  saveDefaults: 'Save project roles as a lineup',
  noProfiles: 'No saved lineups. Save the current role and model setup as a lineup to apply it in one click when you launch.',
  unknown: 'Unknown',
  working: 'Working...',
  on: 'On',
  off: 'Off',
  layout: {
    appearance: 'Appearance', sound: 'Sound', reading: 'Reading aids',
    deviceNote: 'Appearance, sound and reading preferences apply immediately in this browser.',
    themeHelp: 'Light or dark interface.',
    languageHelp: 'The language of Studio and of the summaries it writes.',
    motionHelp: 'Follow the system setting, keep full animations on, or turn most animations off.',
    soundHelp: 'Plays a sound when a run needs you or finishes, and when you switch between light and dark.',
    typewriterHelp: 'Assistant and brainstorm replies appear as if typed.',
    lensHelp: 'Mark technical terms and explain them when you point at them.',
    knownWords: 'Words you know',
    notificationsHelp: 'Shows a system notification when a run needs you or finishes (Studio must stay open).',
    browserNotifications: 'Run alert pop-ups',
    browserNotificationsAsk: 'Turning this on asks the browser for permission.',
    browserNotificationsOff: 'Pop-ups are paused in this browser. Turn this back on to resume; the browser permission is not revoked.',
    browserPermission: 'Browser permission',
    channelsHelp: 'The engine sends these on run events, without a browser: webhook, Windows desktop notification and terminal bell. Configure them in the repository baton.toml; this only sends a test.',
    runTestAgain: 'Test again',
    runTest: 'Send test',
    check: 'Check',
    scanGroup: 'Scanning',
    budgetHelp: 'Whether automatic model and effort choices lean toward cost or quality.',
    doctorHelp: 'Checks that each tool configured in baton.toml starts and is signed in.',
    doctorItem: 'baton.toml entry: {name}',
    testResult: 'Test result',
    runPolicy: 'Run policy', rolesAndModels: 'Roles and models', diagnosis: 'Failure diagnosis',
    projectNote: 'Saved to .baton/baton.toml in this repository and used by later runs.',
    role: 'Role',
    limitsSummaryNone: 'No limits',
    limitsEdit: 'Edit limits',
    deviceData: 'This device',
    lineups: 'Saved lineups', pricing: 'Model pricing',
    pricingHelp: 'Price per million tokens, used only for Studio cost estimates; it does not change what providers charge.',
    costEstimates: 'Cost estimates',
    autoTeam: 'Auto-assemble panel specialists',
    autoTeamHelp: 'When on, each expert panel picks its specialists for you (you can still adjust them that time); when off, your last hand-picked specialists are reused.',
    draftReset: 'Discard this project blueprint draft',
    draftResetButton: 'Discard draft',
    pricingOpen: 'View and edit',
    resetHelp: 'Discards the saved blueprint draft for this project; the blueprint starts fresh next time. Runs that already started keep going.',
    about: 'About',
    loading: 'Loading...',
  },
  appliesImmediately: 'This page writes to .baton/baton.toml in this repository as the default for later runs (a single launch can override it). Choices and switches save at once; a form saves when you click Save.',
  channelNames: { webhook: 'Webhook', desktop_toast: 'Desktop notification', terminal_bell: 'Terminal bell' },
  reasonText: {
    not_configured: 'Not configured', not_windows: 'Only available on Windows', not_a_tty: 'No terminal attached',
    invalid_url: 'Invalid address', delivery_failed: 'Delivery failed', unresolved: 'Address could not be resolved',
    toast_failed: 'The notification could not be shown', bell_failed: 'The bell could not ring', failed: 'Failed',
    skipped: 'Skipped', unknown: 'Unknown reason',
  },
  effortNames: { minimal: 'Minimal', low: 'Low', medium: 'Medium', high: 'High', xhigh: 'XHigh', max: 'Max', ultra: 'Ultra' },
  regression: {
    title: 'Advanced',
    label: 'Speed up full Python tests',
    version: 'Local version', fingerprint: 'Build ID', passed: 'Startup checks passed', unverified: 'Unverified',
    protections: 'Planning, dispatch, test discovery and receipt verification',
    verify: 'Start Studio from its desktop shortcut to verify the local version and all four protections.',
    windows: 'Use WSL2 for VibeBaton and run Windows checks locally. If WSL2 is unavailable, run everything on Windows.',
    off: 'Full VibeBaton tests run on Windows. Turn this on to use WSL2.',
    linux: 'Linux already runs tests in parallel. Acceleration stays on.',
    other: 'This system runs tests in parallel by default.',
    next: 'Applies to the next full run in Studio or the project runner. Targeted tests stay the same.',
    loadFailed: 'Could not load the test setting.',
    saveFailed: 'Could not save the test setting.',
    saved: 'Full test setting saved',
    retry: 'Retry',
  },
  cliScanCache: {
    label: 'Reuse the CLI scan for (minutes)',
    help: 'Checking the coding tools on this computer takes a few seconds, so a recent result is reused for this long. 0 checks every time; Rescan always checks again.',
    save: 'Save',
    saved: 'CLI scan setting saved',
    invalid: 'Enter a whole number from 0 to 1440.',
    loadFailed: 'The CLI scan setting could not be read.',
  },
  diagnosis: {
    title: 'Failure diagnosis',
    autoDiagnose: 'Diagnose failures automatically (read-only)',
    autoDiagnoseHelp: 'After a run fails, a different model reads the failure in a read-only copy of the repository and suggests what to do. Each diagnosis is a model call that counts toward the run limits.',
    model: 'Diagnosis model',
    modelHelp: 'Defaults to automatic selection (prefers a model different from the failed executor). Changing this takes effect on the next diagnosis; if the chosen model is unavailable, it falls back to automatic selection.',
    modelAuto: 'Automatic (default order)',
    modelNeedsAuto: 'Used only when automatic diagnosis is on.',
    autoApply: 'Apply the suggested action after a diagnosis',
    autoApplyHelp: 'When this is off, every suggested action waits for you to confirm it.',
    autoApplyNeedsAuto: 'Acts only on suggestions from automatic diagnosis, so it has no effect while that is off.',
    loadFailed: 'The diagnosis settings could not be read.',
    saved: 'Diagnosis settings saved',
    confirm: {
      title: 'Apply suggested actions without asking?',
      consequence: 'While a run is unattended overnight, the engine may follow the suggested action on its own: add files to the allowed paths of a task or extend the gate timeout, then retry. Retries call models and cost money.',
      oncePerFailure: 'At most one action is applied for each failure.',
      replanNeedsYou: 'Stopping and replanning always needs your confirmation.',
      mergeNeedsYou: 'You still review and accept the final merge.',
      enable: 'Enable anyway',
      cancel: 'Cancel',
    },
  },
  desktop: {
    title: 'Desktop & Server',
    showConsoleLabel: 'Show console window on launch',
    showConsoleHelp: 'Open a terminal window with server logs when starting Studio from the desktop. Applies on next launch.',
    consoleSaved: 'Startup setting saved',
    restartLabel: 'Restart Studio',
    restartHelp: 'Rebuild frontend assets if needed and restart the local server without interrupting running tasks.',
    restartButton: 'Restart Studio',
    restartConfirmTitle: 'Restart Studio?',
    restartConfirmBody: 'This restarts the local Studio server and reloads the page. Background execution continues uninterrupted.',
    restartConfirmAction: 'Restart',
    restartCancel: 'Cancel',
    restartingTitle: 'Restarting Studio...',
    restartingHint: 'The page will reload automatically once ready.',
    restartFailed: 'Failed to restart Studio',
  },
};
const SETTINGS_ZH: StringShape<typeof SETTINGS_EN> = {
  title: '设置',
  preferences: '偏好设置',
  notifications: '通知',
  providers: '工具与服务',
  project: '项目配置',
  data: '本机数据',
  device: '仅此设备',
  projectDefault: '项目默认',
  theme: '主题',
  dark: '深色',
  light: '浅色',
  language: '语言',
  motion: '动效',
  expression: {
    title: '验收摘要风格',
    reset: '恢复默认',
    tone: { title: '汇报口吻', help: '调整汇报进度时的语气。', options: {
      direct: '干脆直接（默认）', friendly: '温和引导', strict: '严谨审校',
    } },
    clarity: { title: '技术细节', help: '控制摘要中展示的文件名、编号与命令等技术信息。', options: {
      plain: '简单（通俗易懂）', balanced: '适中（带关键文件名）', technical: '专业（显示编号与命令）',
    } },
    structure: { title: '排版方式', help: '控制已完成与待核对事项的呈现结构。', options: {
      bullets: '精简清单（默认）', compact: '紧凑段落', detailed: '展开分节详情',
    } },
  },
  system: '跟随系统',
  full: '始终开启',
  reduced: '减少动效',
  lens: '术语透镜',
  resetWords: '重置',
  knownWordsHelp: '已标记为认识的术语保存在浏览器的',
  knownWordsMarked: '标为「我认识」的术语将不再高亮，重置后恢复。',
  browserStorage: '本地存储',
  permission: '浏览器通知',
  granted: '已允许',
  denied: '已阻止',
  default: '尚未授权',
  unsupported: '不可用',
  test: '通知通道测试',
  testing: '正在测试…',
  projectChannels: '项目通知通道（baton.toml）',
  deniedHelp: '请点击地址栏左侧的网站设置图标，允许通知后返回此页。',
  noChannels: '未检测到已配置的通道。在仓库的 baton.toml 中配置 Webhook、Windows 桌面通知或终端响铃后再测试。',
  sent: '已发送',
  failed: '失败',
  skipped: '已跳过',
  env: 'API 密钥',
  envHelp: '仅使用 API 密钥的工具需要填写，命令行登录的工具无需填写。密钥只保存在本机，不显示明文。',
  set: '已设置',
  unset: '未设置',
  doctor: '连通性自检',
  doctorOk: '检查通过',
  doctorFailed: '检查失败',
  cases: '已导入的案例',
  emptyCases: '暂无已导入案例，在「实验室」导入后将显示于此。',
  remove: '移除',
  version: '版本',
  connection: '运行模式',
  workspace: '工作区',
  localOnly: '连接本地工作区后可用。',
  saveCurrent: '保存当前阵容',
  saveDefaults: '将项目角色保存为阵容',
  noProfiles: '暂无已保存阵容。可将当前角色模型配置存为阵容，启动时一键应用。',
  unknown: '未知',
  working: '处理中…',
  on: '已开启',
  off: '已关闭',
  layout: {
    appearance: '外观', sound: '声音', reading: '阅读辅助',
    deviceNote: '外观、声音和阅读偏好在当前浏览器中立即生效。',
    themeHelp: '浅色或深色界面。',
    languageHelp: '界面和验收摘要使用的语言。',
    motionHelp: '控制界面过渡与动画效果。',
    soundHelp: '在任务等待处理、运行结束或切换主题时播放提示音。',
    typewriterHelp: '助手和头脑风暴的回复逐字显示。',
    lensHelp: '标出专业术语，指向时显示解释。',
    knownWords: '已认识的词',
    notificationsHelp: '运行需要人工处理或结束时弹出系统通知（需保持 Studio 页面打开）。',
    browserNotifications: '运行提醒弹窗',
    browserNotificationsAsk: '打开后浏览器会询问是否允许通知。',
    browserNotificationsOff: '已暂停本浏览器通知弹窗，重新开启即可恢复（不影响已授予的系统权限）。',
    browserPermission: '浏览器权限',
    channelsHelp: '由引擎直接触发（不依赖浏览器），支持 Webhook、Windows 桌面通知和终端响铃。在 baton.toml 中配置，此处仅用于测试。',
    runTestAgain: '重新测试',
    runTest: '发送测试',
    check: '自检',
    scanGroup: '扫描',
    budgetHelp: '自动选择模型与思考强度时的成本与质量偏好。',
    doctorHelp: '检查 baton.toml 中配置的各工具是否可正常启动并已登录。',
    doctorItem: 'baton.toml 配置项：{name}',
    testResult: '测试结果',
    runPolicy: '运行策略', rolesAndModels: '角色与模型', diagnosis: '失败诊断',
    projectNote: '保存到本仓库的 .baton/baton.toml，后续运行都会使用。',
    role: '角色',
    limitsSummaryNone: '未设上限',
    limitsEdit: '修改上限',
    deviceData: '本机',
    lineups: '已保存的阵容', pricing: '模型单价',
    pricingHelp: '每百万 Token 单价，只用于 Studio 估算费用，不影响各家实际计费。',
    costEstimates: '费用估算',
    autoTeam: '专家会诊自动组队',
    autoTeamHelp: '开启后自动推荐专家阵容（发起时仍可调整），关闭则沿用上次手动配置。',
    draftReset: '丢弃本项目的蓝图草稿',
    draftResetButton: '丢弃草稿',
    pricingOpen: '查看与编辑',
    resetHelp: '清空当前项目的蓝图草稿，下次进入将重新开始，不影响已启动的运行。',
    about: '关于',
    loading: '加载中…',
  },
  appliesImmediately: '本页配置写入 .baton/baton.toml 作为后续运行默认值（单次启动可覆盖）。开关即时生效，表单项需点击保存。',
  channelNames: { webhook: 'Webhook 回调', desktop_toast: '桌面通知', terminal_bell: '终端提示音' },
  reasonText: {
    not_configured: '未配置', not_windows: '仅支持 Windows', not_a_tty: '未连接终端',
    invalid_url: '地址无效', delivery_failed: '发送失败', unresolved: '无法解析地址',
    toast_failed: '通知无法显示', bell_failed: '提示音无法播放', failed: '失败',
    skipped: '已跳过', unknown: '原因未知',
  },
  effortNames: { minimal: '极低', low: '低', medium: '中', high: '高', xhigh: '超高', max: '最高', ultra: '极致' },
  regression: {
    title: '高级',
    label: '加速 Python 全量测试',
    version: '本地版本', fingerprint: '运行标识', passed: '启动自检通过', unverified: '未验证',
    protections: '计划生成 · 执行调度 · 测试发现 · 回执签收',
    verify: '请从桌面快捷方式启动 Studio，核验本地版本和四层防护。',
    windows: '优先用 WSL2 运行 VibeBaton 测试，Windows 专项留在本机。WSL2 不可用时，全部在 Windows 运行。',
    off: 'VibeBaton 全量测试都在 Windows 运行。开启后优先使用 WSL2。',
    linux: 'Linux 已原生支持并行测试，加速始终开启。',
    other: '当前系统默认使用原生并行测试。',
    next: '下次用 Studio 或项目脚本跑全量时生效。定向测试不受影响。',
    loadFailed: '无法读取全量测试设置。',
    saveFailed: '无法保存全量测试设置。',
    saved: '已保存全量测试设置',
    retry: '重试',
  },
  cliScanCache: {
    label: '扫描结果保留时长（分钟）',
    help: '在此时间内复用上次扫描结果以加快加载。填 0 则每次重新检查，也可随时手动「重新扫描」。',
    save: '保存',
    saved: '扫描设置已保存',
    invalid: '请输入 0 到 1440 之间的整数。',
    loadFailed: '无法读取扫描设置。',
  },
  diagnosis: {
    title: '失败诊断',
    autoDiagnose: '失败后自动诊断（只读）',
    autoDiagnoseHelp: '运行失败后，由另一个模型在只读副本中分析原因并给出建议（计入调用上限）。',
    model: '诊断模型',
    modelHelp: '默认按系统顺序自动选择（优先与失败执行器异构）。修改后下次自动诊断立即生效；若所选模型当前不可用，将自动回退到默认顺序。',
    modelAuto: '自动（按默认顺序）',
    modelNeedsAuto: '仅在开启「失败后自动诊断」时生效。',
    autoApply: '自动执行诊断建议',
    autoApplyHelp: '关闭后，所有诊断建议均需人工确认。',
    autoApplyNeedsAuto: '仅在开启「自动诊断」时生效。',
    loadFailed: '无法读取失败诊断设置。',
    saved: '失败诊断设置已保存',
    confirm: {
      title: '允许自动执行诊断建议？',
      consequence: '无人值守时，系统可能按建议自动放宽路径白名单、延长门禁超时并重试，会产生额外模型费用。',
      oncePerFailure: '每次失败至多自动执行一次。',
      replanNeedsYou: '停止并重新规划始终需人工确认。',
      mergeNeedsYou: '最终合并仍需人工验收。',
      enable: '仍要开启',
      cancel: '取消',
    },
  },
  desktop: {
    title: '桌面启动与服务',
    showConsoleLabel: '启动时显示控制台窗口',
    showConsoleHelp: '开启后，从桌面启动 Studio 时弹出命令行窗口查看日志，下次启动生效',
    consoleSaved: '启动设置已保存',
    restartLabel: '重启 Studio',
    restartHelp: '按需重建前端并重启本地服务，不影响后台施工任务',
    restartButton: '重启 Studio',
    restartConfirmTitle: '确认重启 Studio？',
    restartConfirmBody: '将重启本地服务并刷新页面，正在执行的后台施工任务不受影响。',
    restartConfirmAction: '确认重启',
    restartCancel: '取消',
    restartingTitle: '正在重启 Studio…',
    restartingHint: '服务就绪后将自动刷新页面',
    restartFailed: '重启请求失败',
  },
};

const PALETTE_EN = {
  open: 'Command palette',
  placeholder: 'Search places, runs, switches or terms',
  results: 'Results',
  empty: 'Nothing matches.',
  groups: {
    inbox: 'Waiting for you',
    navigation: 'Go to',
    switches: 'Switches',
    runs: 'Recent runs',
    terms: 'Glossary terms',
  },
  commands: {
    'nav.blueprint': 'Blueprint',
    'nav.build': 'Build',
    'nav.signoff': 'Sign-Off',
    'nav.lab': 'Workflow Lab',
    'nav.workbench': 'Back to workbench',
    'settings.preferences': `${SETTINGS_EN.title}: ${SETTINGS_EN.preferences}`,
    'settings.notifications': `${SETTINGS_EN.title}: ${SETTINGS_EN.notifications}`,
    'settings.providers': `${SETTINGS_EN.title}: ${SETTINGS_EN.providers}`,
    'settings.assistant': `${SETTINGS_EN.title}: Assistant`,
    'settings.project': `${SETTINGS_EN.title}: ${SETTINGS_EN.project}`,
    'settings.data': `${SETTINGS_EN.title}: ${SETTINGS_EN.data}`,
    'dock.timeline': 'Dock: Timeline',
    'dock.terminal': 'Dock: Model calls',
    'dock.gates': 'Dock: Gates',
    'dock.relay': 'Dock: Relay',
    'nav.glossary': 'Glossary',
    'nav.briefing': 'Activity since you left',
    'switch.termLens': SETTINGS_EN.lens,
    'switch.theme': SETTINGS_EN.theme,
    'switch.language': SETTINGS_EN.language,
    'switch.sound': 'Sounds',
    'switch.motion': SETTINGS_EN.motion,
    'switch.typewriter': 'Typewriter effect',
  },
};

const PALETTE_ZH: StringShape<typeof PALETTE_EN> = {
  open: '命令面板',
  placeholder: '搜索页面、运行、开关或术语',
  results: '结果',
  empty: '没有匹配项。',
  groups: {
    inbox: '待处理',
    navigation: '前往',
    switches: '开关',
    runs: '最近运行',
    terms: '术语',
  },
  commands: {
    'nav.blueprint': '蓝图',
    'nav.build': '施工',
    'nav.signoff': '验收',
    'nav.lab': '工作流实验室',
    'nav.workbench': '返回工作台',
    'settings.preferences': `${SETTINGS_ZH.title}：${SETTINGS_ZH.preferences}`,
    'settings.notifications': `${SETTINGS_ZH.title}：${SETTINGS_ZH.notifications}`,
    'settings.providers': `${SETTINGS_ZH.title}：${SETTINGS_ZH.providers}`,
    'settings.assistant': `${SETTINGS_ZH.title}：助手`,
    'settings.project': `${SETTINGS_ZH.title}：${SETTINGS_ZH.project}`,
    'settings.data': `${SETTINGS_ZH.title}：${SETTINGS_ZH.data}`,
    'dock.timeline': '底栏：时间线',
    'dock.terminal': '底栏：模型调用',
    'dock.gates': '底栏：门禁',
    'dock.relay': '底栏：接力泳道',
    'nav.glossary': '术语表',
    'nav.briefing': '离开期间的动态',
    'switch.termLens': SETTINGS_ZH.lens,
    'switch.theme': SETTINGS_ZH.theme,
    'switch.language': SETTINGS_ZH.language,
    'switch.sound': '声音',
    'switch.motion': SETTINGS_ZH.motion,
    'switch.typewriter': '打字机效果',
  },
};

export interface Messages {
  approvalPolicy: StringShape<typeof APPROVAL_POLICY_EN>;
  settings: StringShape<typeof SETTINGS_EN>;
  palette: StringShape<typeof PALETTE_EN>;
  landing: { unavailable: string; pendingSelection: string } & Record<ReasonCode, string>;
  docTitle: string;
  header: {
    localConnected: string;
    standaloneDemo: string;
    languageAria: string;
    guideButton: string;
    switchToLight: string;
    switchToDark: string;
    soundButtonAria: string;
    soundTitle: string;
    soundToggleLabel: string;
    soundVolumeLabel: string;
    soundPreview: string;
    soundOn: string;
    soundOff: string;
    modeReplay: string;
    /** Navigation between the workbench and the offline workflow lab. */
    lab: string;
    backToWorkbench: string;
    projectDefaults: string;
  };
  tabs: {
    ariaLabel: string;
    canvas: string;
    sidebar: string;
    inspector: string;
  };
  splitPane: {
    sidebarHandleLabel: string;
    inspectorHandleLabel: string;
    resizeHint: string;
  };
  sidebar: {
    presetsTitle: string;
    nodePaletteTitle: string;
    importExportTitle: string;
    importButton: string;
    exportButton: string;
    shareButton: string;
    validationTitle: string;
    notValidated: string;
    valid: string;
    validWithWarnings(count: number): string;
    invalidWithErrors(count: number): string;
    presetCounts(nodes: number, edges: number): string;
    difficulty: Record<string, string>;
    roleMustBeString(index: number): string;
    liveRunTitle: string;
    liveRunHint: string;
    liveRunTasks(passed: number, total: number): string;
    liveRunActiveBadge: string;
  };
  transfer: {
    sectionTitle: string;
    sectionSubtitle: string;
    recipeBadge: string;
    caseBadge: string;
    importCard: { title: string; desc: string };
    exportRecipeCard: { title: string; desc: string };
    exportCaseCard: { title: string; desc: string };
    importModal: {
      title: string;
      dropHint: string;
      pasteLabel: string;
      detectRecipe: string;
      detectCase: string;
      invalid: string;
      nodes: string;
      edges: string;
      duration: string;
      tasks: string;
      validationOk: string;
      validationFail: string;
      redactionClean: string;
      redactionWarn: string;
      applyRecipe: string;
      loadCase: string;
      overwriteWarning: string;
      errors: {
        sizeLimit: string;
        notTransfer: string;
        caseSchema: string;
        caseFields: string;
        caseTutorialFlag: string;
        caseMeta: string;
        caseRedaction: string;
        caseTraceEmpty: string;
        caseTraceEvent: string;
        unreachableNode(id: string): string;
        graph: {
          notObject(path: string): string;
          missingField(path: string, name: string): string;
          wrongType(path: string, name: string, type: string): string;
          unknownNodeType(type: string, path: string): string;
          badPosition(path: string): string;
          handlesNotStrings(path: string): string;
          maxLoopsNotInteger(path: string): string;
          noNodes: string;
          duplicateNode(id: string): string;
          duplicateEdge(id: string): string;
          danglingSource(edge: string, node: string): string;
          danglingTarget(edge: string, node: string): string;
          noEntry: string;
          unboundedCycle(path: string): string;
        };
      };
    };
    exportRecipeModal: {
      title: string;
      assurance: string;
      download: string;
      copyJson: string;
      copyLink: string;
      copied: string;
      previewToggle: string;
      counts(nodes: number, edges: number): string;
      manualCopyHint: string;
    };
    exportCaseModal: {
      title: string;
      titleLabel: string;
      includeReviews: string;
      anonymize: string;
      checklistTitle: string;
      secrets: string;
      paths: string;
      emails: string;
      ips: string;
      diffs: string;
      stacks: string;
      verifiedClean: string;
      notClean: string;
      download: string;
      copyJson: string;
      copied: string;
      defaultTitle: string;
      previewReplay: string;
      loading: string;
      error: string;
    };
    playback: {
      startPrefix: string;
      switcherLabel: string;
      importAnother: string;
      summaryPill(
        elapsed: string,
        passed: number,
        total: number,
        options?: { separator?: string; clean?: boolean },
      ): string;
    };
  };
  nodeTypes: Record<NodeType, string>;
  nodeStates: Partial<Record<ExecutionState, string>>;
  nodeCard: {
    parallelWorkersTitle: string;
    microReview: string;
    /** Marks a node whose models were chosen by hand for this run. */
    manual: string;
  };
  liveClock: {
    live: string;
    liveBadgeLabel: string;
  };
  attention: Record<AttentionTitleKey, string> & {
    humanAttentionRequired: string;
    approve: string;
    reject: string;
    resume: string;
    viewBattleReport: string;
    enableDesktopAlerts: string;
    notificationsEnabled: string;
    notificationsBlocked: string;
    dismiss: string;
    rejectNotePlaceholder: string;
    fallbackDetails: Record<AttentionCategory, string>;
    docTitlePrefix: string;
    badges: Record<AttentionCategory, string>;
  };
  playback: {
    scenarioAria: string;
    scenarios: Record<Scenario, string>;
    scenarioModeBadge: string;
    scenarioDescriptions: Record<Scenario, string>;
    scenarioUnsupported: Record<Exclude<Scenario, 'happy_path'>, (presetName: string) => string>;
    switchScenarioPreset(presetName: string, scriptLabel: string): string;
    replayButton: string;
    replayTitle: string;
    exitReplay: string;
    play: string;
    pause: string;
    stepBack: string;
    stepForward: string;
    reset: string;
    speedAria(speed: number): string;
    stepCount(step: number, total: number): string;
    ready: string;
    waitValidation: string;
    traceKinds: Record<TraceKind, string>;
  };
  inspector: {
    asideAria: string;
    tablistAria: string;
    tabInspector: string;
    tabTrace: string;
    detailsId: string;
    detailsName: string;
    detailsDifficulty: string;
    detailsDescription: string;
    detailsNodes: string;
    detailsEdges: string;
    emptyHint: string;
    nodeHeadingPrefix: string;
    edgeHeadingPrefix: string;
    fields: {
      label: string;
      role: string;
      provider: string;
      model: string;
      maxLoops: string;
      sourceHandle: string;
      sourceHandlePlaceholder: string;
      targetHandle: string;
      targetHandlePlaceholder: string;
    };
    saveHotReload: string;
    canvasImmediateNote: string;
    demoHotSwapHintPrefix: string;
    demoHotSwapHintSuffix: string;
    traceTitle: string;
    traceAria: string;
    noTrace: string;
    liveSectionAria: string;
    liveTitle: string;
    reconnecting: string;
    runSyncing: string;
    runSyncFailed: string;
    runHistoryLabel: string;
    runHistoryOption(id: string, status: string, passed: number, total: number, elapsed: string): string;
    stageTimingTitle: string;
    modelRuntimeTitle: string;
    billingTitle: string;
    billingTotalCost(usd: string): string;
    billingTokens(prompt: string, completion: string, cached: string): string;
    billingPerModel(prompt: string, completion: string): string;
    billingExactBadge: string;
    /** Shown instead of an amount when no call reported a cost, in every cost display. */
    billingNotReported: string;
    billingCoverage(reported: number, total: number): string;
    totalElapsed(elapsed: string): string;
    estimatedTag: string;
    callCount(count: number): string;
    avgDuration(avg: string): string;
    taskDetailHint: string;
    taskDetailTitle: string;
    taskDetailModel: string;
    taskDetailDuration: string;
    taskDetailCounters(heal: number, reject: number, escalated: number): string;
    taskDetailFiles: string;
    taskDetailLastError: string;
    taskDetailEvents: string;
    taskDetailNoEvents: string;
    startRealRun: string;
    battleReport: string;
    pauseRun: string;
    resumeRun: string;
    decisionNote: string;
    approve: string;
    reject: string;
    tasksAria: string;
    table: {
      id: string;
      title: string;
      tier: string;
      status: string;
      assignee: string;
    };
    noTasks: string;
    noRuns: string;
    runStatuses: Record<string, string>;
    eventLogTitle: string;
    eventLogAria: string;
    mergeConflictEventKinds: {
      merge_conflict_detected: string;
      merge_conflict_resolved: string;
      merge_conflict_failed: string;
    };
    noEvents: string;
    originalNote: string;
    planningStageLabel: string;
    /** Stage timing label for the 00_PANEL phase. */
    panelStageLabel: string;
    /** Live-graph node labels for panel-mode runs. */
    liveGraphNodes: {
      specialist: string;
      synthesizer: string;
    };
    modalReportTitle: string;
    reportRendered: string;
    reportRaw: string;
    reportCopy: string;
    copiedInline: string;
    rfcSourceLegend: string;
    rfcMarkdownOption: string;
    rfcRepoPathOption: string;
    rfcMarkdownAria: string;
    rfcRepoPathAria: string;
    runModeLabel: string;
    runModes: {
      overnight: string;
      interactive: string;
    };
    cancel: string;
    startRun: string;
    errors: {
      enterRelativePath: string;
    };
    modalCloseAria: string;
  };
  toasts: {
    imported(name: string): string;
    loadedShared(name: string): string;
    invalidShared(reason: string): string;
    shareCopied: string;
    shareUpdatedBar: string;
    replayLoaded: string;
    unknownPreset(id: string): string;
    savedRole(role: string, model: string): string;
    reportCopied: string;
  };
  quickStart: {
    title: string;
    subtitle: string;
    tablistAria: string;
    tabQuickStart: string;
    tabLegend: string;
    tabTutorial: string;
    steps: {
      tryStarterTitle: string;
      tryStarterDesc: string;
      watchReplayTitle: string;
      watchReplayDesc: string;
      inspectNodeTitle: string;
      inspectNodeDesc: string;
    };
    tutorialChapters: readonly {
      title: string;
      summary: string;
      points: readonly string[];
    }[];
    legendTiersTitle: string;
    legendTiers: readonly { key: string; name: string; desc: string }[];
    legendEdgesTitle: string;
    legendEdges: readonly { tone: 'normal' | 'retry' | 'escalate'; name: string; desc: string }[];
    shortcutsTitle: string;
    shortcuts: readonly { keys: string; desc: string }[];
    dontShowAgain: string;
    getStarted: string;
  };
  tour: {
    startTourButton: string;
    startTourBanner: string;
    stepProgress(current: number, total: number): string;
    next: string;
    prev: string;
    skip: string;
    finish: string;
    clickHint: string;
    steps: Record<TourStepId, { title: string; description: string; hint: string }>;
  };
  tutorialDiagrams: {
    relayCaption: string;
    relayAria: string;
    guidedFlowCaption: string;
    guidedFlowAria: string;
    sandboxCaption: string;
    sandboxAria: string;
    l0User: string;
    l1Planner: string;
    l3Workers: string;
    mechanicalGate: string;
    l2Reviewer: string;
    finalMerge: string;
    budgetRecipe: string;
    wizardGuards: string;
    liveSync: string;
    bilingualReport: string;
    worktrees: string;
    whitelistRevert: string;
    mainBranch: string;
  };
  recipePlaza: {
    title: string;
    filters: Record<'all' | 'ready_on_host' | Exclude<PresetCategory, 'general'>, string>;
    hostReady: string;
    hostMissing: string;
    costTiers: Record<CostTier, string>;
  };
  budgetProfile: {
    label: string;
    options: Record<BudgetProfile, { label: string; tooltip: string }>;
  };
  pricing: {
    title: string;
    openButton: string;
    syncButton: string;
    lastSynced: string;
    neverSynced: string;
    autoSyncEvery24h: string;
    stale: string;
    syncing: string;
    syncFailed: string;
    columns: Record<'model' | 'source' | 'input' | 'cached' | 'output' | 'actions', string>;
    unit: string;
    sourceCustom: string;
    sourceOfficialCache: string;
    sourceBuiltin: string;
    edit: string;
    save: string;
    cancel: string;
    resetToOfficial: string;
    invalidNumber: string;
    saved: string;
    saveFailed: string;
    close: string;
    searchLabel: string;
    searchPlaceholder: string;
    clearSearch: string;
    searchCount(shown: number, total: number): string;
    noMatches: string;
    previousPage: string;
    nextPage: string;
    pricePage(page: number, total: number): string;
  };
  nodeReadiness: {
    statuses: Record<'ready' | 'cooldown' | 'missing', string>;
    doctorButton: string;
    demoResultNote: string;
    doctorTimeout: string;
    latency(milliseconds: number): string;
    installHint: string;
    dshInstallHint: string;
    pinModelOverride: string;
  };
  credentials: {
    title: string;
    keyLabels: Record<CredentialKey, string>;
    save: string;
    clear: string;
    help: string;
    notSet: string;
    fromEnv: string;
    savedAs: string;
    set: string;
    replace: string;
    cancel: string;
    placeholder: string;
    savedToast: string;
    clearedToast: string;
    check: string;
    checking: string;
    verify: Record<'valid' | 'invalid' | 'unknown' | 'not_set' | 'unsupported', string>;
    reasons: Record<'network' | 'rate_limited' | 'unexpected_status' | 'workspace_required' | 'no_endpoint', string>;
    workspace: {
      label: string;
      help: string;
      placeholder: string;
      saved: string;
      cleared: string;
    };
  };
  wizard: {
    fields: {
      goal: string;
      constraints: string;
    };
    readinessScore(score: number): string;
    warnings: {
      title: string;
      missingSections: string;
      missingVerificationCommand: string;
      unsafeForOvernight: string;
      ambiguityMarker(marker: string): string;
      questionInHeading: string;
      shortGoal: string;
      unnumberedAcceptance: string;
    };
    runModes: Record<'overnight' | 'interactive', string>;
  };
  guided: {
    m3: GuidedM3Messages;
    limits: {
      title: string;
      none: string;
      unavailable: string;
      description: string;
      fields: Record<'max_invocations' | 'max_model_minutes' | 'max_reported_cost_usd', string>;
      costHint: string;
      save: string;
      saved: string;
      invalidWhole: (field: string) => string;
      invalidNumber: (field: string) => string;
      value: {
        max_invocations: (n: number) => string;
        max_model_minutes: (n: string) => string;
        max_reported_cost_usd: (usd: string) => string;
      };
      usage: {
        max_invocations: (used: string, max: string) => string;
        max_model_minutes: (used: string, max: string) => string;
        max_reported_cost_usd: (used: string, max: string) => string;
      };
      unreported: (n: number) => string;
      badge: string;
      pause: {
        max_invocations: (used: string, max: string) => string;
        max_model_minutes: (used: string, max: string) => string;
        max_reported_cost_usd: (used: string, max: string) => string;
      };
      resume: {
        max_invocations: (n: number) => string;
        max_model_minutes: (n: string) => string;
        max_reported_cost_usd: (usd: string) => string;
      };
      resumeRemoved: string;
    };
    steps: readonly { title: string; hint: string }[];
    workbench: {
      stepsAria: string;
      waitingForRun: string;
      nodeHint: string;
      pausedBanner: string;
      executorRecoveredBanner: string;
      archivedNotice: string;
      resumeRun: string;
      currentTeamPrefix: string;
    };
    setup: {
      pickFolder: string;
      applyPath: string;
      resetPath: string;
      pathPlaceholder: string;
      currentFolder: string;
      browsing: string;
      switchingFolder: string;
      initializingGit: string;
      gitReady: string;
      gitMissing: string;
      initGit: string;
      firstCommitMissing: string;
      createFirstCommit: string;
      creatingFirstCommit: string;
      firstCommitDone: string;
      continueNeedsHistory: string;
      nextStepNote: string;
      scanClis: string;
      aiTools: string;
      checkingStatus: string;
      rescan: string;
      scanning: string;
      scanSummary: (ready: number, total: number) => string;
      filterAll: string;
      filterReady: string;
      filterNeedsSetup: string;
      install: string;
      installing: string;
      installConsent: string;
      login: string;
      openingLogin: string;
      needsLogin: string;
      ready: string;
      loginUnverified: string;
      loginUnverifiedForTool: (tool: string) => string;
      missing: string;
      keysMissing: string;
      keysJoiner: string;
      downloadPrereq: (name: string) => string;
      installPrereq: (name: string) => string;
      prereqInstallNote: string;
      prereqRestartNeeded: string;
      tiers: { official: string; community: string };
      lineupReady: string;
      lineupMissing: string;
      presetAllProvider: (provider: string) => string;
      customizeRoles: string;
      hideCustomizeRoles: string;
      resetLineup: string;
      customBadge: string;
      useLineup: string;
      useCustomLineup: string;
      savedProfilesTitle: string;
      saveProfilePlaceholder: string;
      saveProfileButton: string;
      savingProfile: string;
      profileSaved(name: string): string;
      profileApplied(name: string): string;
      deleteProfileAria(name: string): string;
      lastUsedBadge: string;
      lastUsedNamedBadge(name: string): string;
      installedDone: string;
      folderSelected: string;
      gitEnabledDone: string;
      effortUnverified: string;
      effortUnverifiedTitle: string;
      savedTeamCorrected: (changes: string) => string;
      apiKeysTitle: string;
      apiKeysSummary: (configured: number, total: number) => string;
      apiKeysShow: string;
      apiKeysHide: string;
      apiKeysNote: string;
      apiKeyPlaceholder: string;
      apiKeySaving: string;
      apiKeySaved: string;
      apiKeyEnvSource: string;
      apiKeyMissing: string;
      needsApiKeyForTeam: (envKey: string) => string;
      configureApiKeyAction: string;
      teamNeedsApiKeyNote: (names: string, keys: string) => string;
      syncModels: string;
      syncingModels: string;
      modelsSyncedDone: (added: number) => string;
      modelsDailyHint: string;
      modelsSyncFailed: string;
      providerColumnLabel: string;
      modelColumnLabel: string;
      effortColumnLabel: string;
      modelGroupLatest: string;
      modelGroupLegacy: string;
      effortUnsupported: string;
      /** Switch beside the effort for a model whose tool offers the fast tier. */
      speedFast: string;
      speedFastHint: string;
    };
    brainstorm: {
      openTitle: string;
      openHint: string;
      examplesTitle: string;
      moreExamples: string;
      inputPlaceholder: string;
      inputHint: string;
      send: string;
      notSure: string;
      typewriter: string;
      restart: string;
      restartConfirm: string;
      restartConfirmBody: string;
      restartConfirmAction: string;
      waitUnderstanding: string;
      waitDrafting: string;
      waitSlow: string;
      blueprintTitle: string;
      emptyCard: string;
      progress: (clear: number, total: number) => string;
      progressAssumed: (count: number) => string;
      items: { what: string; who: string; scope: string; limits: string; done: string };
      statuses: { clear: string; assumed: string; open: string };
      editItem: string;
      editPrefill: (item: string) => string;
      assumptionsTitle: string;
      notReadyMissing: (items: string) => string;
      notReadyCheck: string;
      notReadyLineup: string;
      offlineNotice: string;
      liveFailed: (reason: string) => string;
      retry: string;
      confirmLaunch: string;
      launching: string;
      showRfc: string;
      hideRfc: string;
    };
    crossReview: {
      switchLabel: string;
      ineligibleReasons: Record<CrossReviewIneligibleReason, string>;
      title: string;
      seats: string;
      synthesizer: string;
      plannedCallsChange(before: number, after: number): string;
      limitsInEffect: string;
      costNote: string;
      confirmEnable: string;
      cancel: string;
      planChanged: string;
      endorse: string;
      challenge: string;
      notReviewed: string;
      codeContentUnverified: string;
      synthesizerVerdict: string;
    };
    /** The Blueprint fast lane for people who already have their RFC written. */
    pasteRfc: {
      title: string;
      editTitle: string;
      hint: string;
      switchToPaste: string;
      switchToEdit: string;
      switchToChat: string;
      previewTitle: string;
      previewEmpty: string;
      reviewDraftLaunch: string;
      recommending: string;
      recommendFailed: string;
      retry: string;
      dropTooLarge: string;
      dropNotText: string;
      draftActions: {
        formatWithModel: string;
        fillTemplate: string;
        appendMissingSections: string;
        viewTemplate: string;
        copyTemplate: string;
        copyFormattingPrompt: string;
        carryDraftIntoChat: string;
        clipboardUnavailable: string;
        templateAlreadyComplete: string;
      };
      format: {
        start: string;
        elapsedSeconds: (seconds: number) => string;
        adopt: string;
        downloadMd: string;
        restoreOriginal: string;
        confirmRestoreTitle: string;
        confirmRestoreBody: string;
        noReadyModel: string;
        failed: string;
      };
    };
    nodeDetail: {
      title: string;
      summary: string;
      model: string;
      elapsed: string;
      cost: string;
      tests: string;
      changedFiles: string;
      verdict: string;
      close: string;
      backToOverview: string;
      loadFailed: string;
      statuses: Record<string, string>;
      testStatuses: Record<string, string>;
      verdicts: Record<string, string>;
    };
    decision: {
      title: string;
      submit: string;
      submitApprove: string;
      submitReject: string;
      submitting: string;
      noteLabel: string;
      kindPlanAmendment: string;
      kindMergeConflict: string;
      kindGeneral: string;
      gatePassed: string;
      gateFailed: string;
      progressLabel: string;
      blockerLabel: string;
      allowedPathsLabel: string;
      suggestedFixLabel: string;
      detailsToggle: (count: number) => string;
      exemptLead: (version: number) => string;
      authExpired: {
        unknownTool: string;
        login(tool: string, command: string): string;
        apiKey(tool: string, key: string): string;
        relogin(tool: string): string;
        stillNotReady: string;
      };
      gateEnvironmentError: {
        notice(command: string, reason: string): string;
      };
      /** The stop after planning that the launch option asks for; not an approval gate. */
      planSignoff: {
        title: string;
        hint: string;
        approve: string;
        approveHint: string;
        reject: string;
        rejectHint: string;
        effect: string;
        /** The task panel's back button while this decision is open; it returns to the decision card. */
        back: string;
      };
    };
    /** Build: the read-only relay graph, the context drawer and the handoff card. */
    relay: {
      legendAria: string;
      legendRecorded: string;
      legendPlanned: string;
      drawerAria: string;
      details: string;
      unknown: string;
      notRecorded: string;
      handoffsFailed: string;
      retry: string;
      failureRecovery: {
        retryWithModel: string;
        confirmTitle: string;
        modelLabel: string;
        effortLabel: string;
        modelNoteLabel: string;
        scopeNote: string;
        submitRetry: string;
        cancel: string;
        failedSuffix: string;
        manualTakeover: string;
        noWorktreeHint: string;
        prepare: string;
        preparing: string;
        worktreePath: string;
        milestoneBranch: string;
        copy: string;
        copied: string;
        status: {
          invalidBase: string;
          dirty(count: number): string;
          ahead(count: number): string;
          awaitingCommit: string;
        };
        reviewNoteLabel: string;
        refresh: string;
        handBack: string;
        errors: {
          WORKTREE_DIRTY: string;
          NO_HANDOFF_COMMIT: string;
          INVALID_HANDOFF_BASE: string;
          RUN_NOT_FAILED: string;
          RUN_BUSY: string;
          HANDOFF_UNAVAILABLE: string;
          PROVIDER_NOT_READY: string;
          INVALID_INPUT: string;
        };
      };
      /** Models chosen by hand for one task or milestone that has not run yet. */
      nodeModels: {
        taskTitle: string;
        milestoneTitle: string;
        taskHint: string;
        milestoneHint: string;
        executeModel: string;
        taskReviewModel: string;
        taskReviewNote: string;
        reviewModel: string;
        fixModel: string;
        model: string;
        effort: string;
        useDefault: string;
        apply: string;
        reset: string;
        saveFailed: string;
        errors: Record<NodeModelErrorCode, string>;
      };
      decisionTitle(taskId: string): string;
      replyToTask(taskId: string): string;
      /** Names the run a task decision belongs to, next to its short ID. */
      inRun: string;
      viewingRun: string;
      backToCurrent: string;
      backToBlueprint: string;
      loadingRun(shortId: string): string;
      loadRunFailed(shortId: string): string;
      /** A decision of the whole run, for example a milestone review asking to change the plan. */
      runDecisionTitle(shortId: string): string;
      runDecisionMilestone(milestoneId: string): string;
      runDecisionHint: string;
      approveRun(shortId: string): string;
      rejectRun(shortId: string): string;
      overview: {
        title: string;
        statuses: Record<string, string>;
        statusOther(status: string): string;
        tasksDone(done: number, total: number): string;
        holder(names: string): string;
        noHolder: string;
        runId: string;
        runStatus: string;
        pauseRun(shortId: string): string;
        resumeRun(shortId: string): string;
        stopRun(shortId: string): string;
        exportCase: string;
        planLint: {
          title: string;
          warnings: string;
          info: string;
          undetermined: string;
          none: string;
          noRecord: string;
          relinted: string;
          failed: string;
          expand: string;
          collapse: string;
          checks: Record<PlanLintCheck, string>;
        };
      };
      panelTrace: {
        loading: string;
        loadFailed: string;
        noRecord: string;
        noRecordForMember: string;
        failedTitle: string;
        noErrorRecorded: string;
        unstructured: string;
        reportUnavailable: string;
        truncated(bytes: number): string;
        headings: Record<'finding' | 'recommendation' | 'risk', string>;
        noneUnderHeading: string;
        citedPaths: string;
        notFound: string;
        byline: string;
        adoptedIn(topic: string): string;
        turnedDownIn(topic: string): string;
        conflictIn(topic: string): string;
        notReferenced: string;
        reasonLabel: string;
        noReason: string;
        fullReport: string;
        decisionsMissing: string;
        decisionsMalformed: string;
        decisionsErrorLabel: string;
        decisionsHaveInvalid: string;
        noDisagreement: string;
        disagreementsTitle: string;
        otherDecisionsTitle: string;
        decisionLabel: string;
        ruleLabel: string;
        rules: Record<'code_truth_and_security' | 'simplicity' | 'ux_refinement' | 'project_rule' | 'unspecified', string>;
        sideAdopted: string;
        sideTurnedDown: string;
        noneAdopted: string;
        invalidRefsTitle: string;
        invalidRole: Record<'adopted' | 'turned_down' | 'conflict', string>;
        openProposal(id: string, perspective: string): string;
        masterSpecTitle: string;
        masterSpecUnavailable: string;
        countsLine(proposals: number, decisions: number, disagreements: number): string;
      };
      node: {
        states: Record<ExecutionState, string>;
        kinds: Record<string, string>;
        portsTitle: string;
        ports: Record<string, string>;
        status: string;
        role: string;
        cost: string;
        skippedInLean: string;
        notCalled: string;
        noModelCall: string;
      };
      handoff: {
        eyebrow: string;
        recorded(time: string): string;
        unknownStatus: string;
        recordedSummary(from: string, to: string): string;
        unknownSummary: string;
        deliverables: string;
        sides: { from: string; to: string };
        callStatus: string;
        viewPrompt: string;
        viewOutput: string;
        loading: string;
        truncated: string;
        changedFiles: string;
        noChangedFiles: string;
        gates: string;
        noReceipts: string;
        exitCode(code: number): string;
        /** A gate command that could not start: its reason replaces the exit code. */
        couldNotRun(reason: string): string;
        receiptPassed: string;
        receiptFailed: string;
        scopes: Record<'task' | 'milestone' | 'merge' | 'final', string>;
        outputTail: string;
        review: string;
        reviewer: string;
        takeover: string;
        takeoverStatus: string;
        takeoverHolder: string;
        blocked: string;
        noBlocked: string;
      };
    };
    /** Build and Sign-Off: the bottom dock with the latest event, the timeline, model calls and gate receipts. */
    evidence: {
      title: string;
      plainGuide: string;
      plainLabel: string;
      note: string;
      summary(passed: number, failed: number, total: number, environmentError?: number): string;
      criterion: string;
      evidenceColumn: string;
      states: Record<'receipt_passed' | 'receipt_failed' | 'receipt_environment_error' | 'files_only' | 'not_linked' | 'bound_not_run', string>;
      passedNote: string;
      failedNote: string;
      environmentErrorNote: string;
      filesOnlyNote: string;
      notLinkedNote: string;
      boundNotRunNote: string;
      exitCodeOkHint: string;
      exitCodeFailHint: string;
      plainTokens: {
        testCommand: string;
        buildCommand: string;
        apiCall: string;
        file: string;
        command: string;
      };
      boundCommands: string;
      proposalAwaiting: string;
      confirmBinding: string;
      confirmFailed: string;
      tickRow(index: number): string;
      requestChangesForTicked: string;
      changeNoteHeader: string;
      runLevelFiles: string;
      runLevelFilesNote: string;
      noRunLevelFiles: string;
      openTask(taskId: string): string;
      receipts(count: number): string;
      files: string;
      runLevel: string;
      runLevelNote: string;
      noRunLevel: string;
      noCriteria: string;
      noRfc: string;
      noReceiptsAtAll: string;
      loading: string;
      failed: string;
      retry: string;
    };
    dock: {
      aria: string;
      expand: string;
      collapse: string;
      noEvents: string;
      tabsAria: string;
      tabs: Record<'timeline' | 'terminal' | 'gates' | 'relay', string>;
      timelineLimit(limit: number): string;
      terminalNote(limit: number): string;
      noCalls: string;
      output: string;
      prompt: string;
      viewMarkdown: string;
      viewRaw: string;
      viewModeAria: string;
      gatesNote: string;
      gatesFailed: string;
      relayNote: string;
      relayFailed: string;
    };
    signOff: {
      title: string;
      testsPassed: string;
      testsSummary(passed: number, total: number): string;
      changedFiles: string;
      battleReport: string;
      approve: string;
      approveInto(branch: string): string;
      revise: string;
      reviseNote: string;
      reviseHint: string;
      reviseSubmit: string;
      rollback: string;
      working: string;
      rollbackHint: string;
      rollbackConfirm: string;
      done: string;
      revisedDone: string;
      rolledBackDone: string;
      kpiTests: string;
      kpiFiles: string;
      kpiCost: string;
      kpiHumanInterventions: string;
      interventionDecision: string;
      interventionFailureAction: string;
      interventionRunControl: string;
      interventionOutcome: string;
      interventionPolicy: string;
      interventionScopeExtension: string;
      interventionRequiredSignoffs(count: number): string;
      interventionNone: string;
      interventionExcludesNote: string;
      workspaceLocation: string;
      openFolder: string;
      openFile: string;
      revealFile: string;
      openFailed: string;
      deliverablesTitle: string;
      deliverablesEmpty: string;
      battleReportInline: string;
      battleReportToggleShow: string;
      battleReportToggleHide: string;
      battleReportLoading: string;
      battleReportFailed: string;
      copyReport: string;
      copiedReport: string;
      /** The code changes of the run on the sign-off page, and line notes on them. */
      diff: {
        title: string;
        fileCount(count: number): string;
        lineCounts(additions: number, deletions: number): string;
        noChanges: string;
        unavailable: {
          legacy_run: string;
          no_result: string;
          commits_missing: string;
        };
        loadError: string;
        viewLabel: string;
        viewPriority: string;
        viewTask: string;
        /** `title` may be empty; then only the ID shows. The same holds for the reasons below. */
        milestoneHeading(milestoneId: string, title: string): string;
        taskHeading(taskId: string, title: string): string;
        milestoneFixes: string;
        otherChanges: string;
        reasons: {
          reviewFlaggedTask(taskId: string, title: string): string;
          reviewFlaggedMilestone(milestoneId: string, title: string): string;
          reworkedTask(taskId: string, title: string): string;
          reworkedMilestone(milestoneId: string, round: number, title: string): string;
          coreTask(taskId: string, title: string): string;
          docs: string;
          test: string;
          routine: string;
        };
        binary: string;
        noHunks: string;
        deferred: string;
        loadFull: string;
        loadingFull: string;
        loadFailed: string;
        retry: string;
        truncated: string;
        lineClipped: string;
        annotateLineNew(line: number): string;
        annotateLineOld(line: number): string;
        /** Read out on a line that a note covers. */
        lineAnnotated: string;
        rangeNew(start: number, end: number): string;
        rangeOld(start: number, end: number): string;
        noteLabel: string;
        save: string;
        cancel: string;
        edit: string;
        remove: string;
        charCount(count: number, limit: number): string;
        notesTitle(count: number): string;
        notesHint: string;
        /** In the action bar next to the note count: approving does not send the notes. */
        notesApproveHint: string;
        noteOptional: string;
        /** In the open revise box: the line notes are sent along with the change request. */
        notesIncluded(count: number): string;
        storageUnavailable: string;
        limitCount(limit: number): string;
        limitText(limit: number): string;
        limitCompiled(limit: number): string;
      };
    };
    errors: {
      dirtyWorkingTree: string;
      notReadyForFinalGate: string;
      rollbackRequiresCompleted: string;
      rollbackMovedPastMerge: string;
      emptyReviseNote: string;
      requestTimedOut: string;
    };
    route: {
      unknownRun(shortId: string): string;
    };
    labLineup: {
      notice: string;
      waiting: string;
      discard: string;
      kept(roles: string): string;
    };
    timeMachine: {
      title: string;
      afterRollback: string;
      railAria: string;
      kinds: {
        original_base: string;
        previous_revision: string;
        pre_merge: string;
        middle: string;
        current: string;
        child: string;
      };
      reasons: {
        middle: string;
        current: string;
        newer: string;
        merged: string;
        not_settled: string;
        base_moved: string;
        read_only: string;
        sha_missing: string;
      };
      previewTitle: string;
      branch: string;
      fromSha: string;
      toSha: string;
      dropped: string;
      kept: string;
      droppedMergeOnly: string;
      keptBranchAndResult: string;
      keptParentChain: string;
      keptBaseCommit: string;
      rfcTitle: string;
      currentRfc: string;
      targetRfc: string;
      rfcLoading: string;
      rfcIdentical: string;
      rfcMissing: string;
      rfcNoneForBase: string;
      rfcSameRevision: string;
      rfcError: string;
      rfcTruncated: string;
      onlyInCurrent: string;
      onlyInTarget: string;
    };
    inbox: {
      label: string;
      buttonAria(count: number): string;
      empty: string;
      windowNote(window: number): string;
      kinds: Record<'waiting_human' | 'ready_for_final_gate' | 'failed' | 'paused' | 'long_cooldown', string>;
      targetTask(taskId: string): string;
      targetMilestone(milestoneId: string): string;
      targetSignOff: string;
      targetRun: string;
      archive: string;
      unarchive: string;
      archived: string;
      archivedToast: string;
      unarchivedToast: string;
      archiveAria(runId: string): string;
    };
    briefing: {
      title: string;
      markAria: string;
      entryLabel: string;
      loading: string;
      noCursor: string;
      empty: string;
      since(when: string): string;
      runSince(when: string): string;
      markAll: string;
      markRun: string;
      openBuild: string;
      openSignOff: string;
      eventCount(count: number): string;
      range(first: string, last: string): string;
      humanInterventions(count: number): string;
      counts: {
        run_completed: string;
        run_failed: string;
        run_paused: string;
        run_resumed: string;
        milestones_passed: string;
        milestones_rejected: string;
        tasks_passed: string;
        tasks_failed: string;
        tasks_escalated: string;
        gate_passed: string;
        gate_failed: string;
        decisions_resolved: string;
        diagnoses: string;
        failure_actions: string;
        failure_actions_auto: string;
        diagnosis_activity: string;
        plan_lint_warnings: string;
        other: string;
      };
      notableTitle: string;
      notableNone: string;
      notableMore(shown: number, total: number): string;
      exitCode(code: number): string;
      /** A gate command that could not start: its reason replaces the exit code. */
      couldNotRun(reason: string): string;
      waitingTitle: string;
    };
    swimlanes: {
      aria: string;
      unknownModel: string;
      openEnded: string;
      duration(sec: string): string;
      callsSummary(calls: number, models: number): string;
    };
    liveOutput: {
      title: string;
      regionAria: string;
      raw: string;
      backToLatest: string;
      noCall: string;
      unavailable: string;
      waiting: string;
      receiving: string;
      ended: string;
      capped: string;
      earlierOmitted: string;
    };
    /** How much work an open decision holds up; at least one of the three counts is above zero. */
    blockedScope(inMilestone: number, laterMilestones: number, laterTasks: number): string;
    quota: {
      sectionTitle: string;
      pillReset(provider: string, clock: string): string;
      pillCooldown(provider: string, remaining: string): string;
      pillBilling(provider: string): string;
      drawerWaitingReset(provider: string, remaining: string, clock: string): string;
      drawerCooldown(provider: string, remaining: string): string;
      drawerBilling(provider: string): string;
    };
    remoteAccess: {
      groupTitle: string;
      groupNote: string;
      enableLabel: string;
      enableDesc: string;
      enableHintDesktop: string;
      loopbackBindNote(port: number): string;
      plaintextLanLabel: string;
      plaintextLanWarning: string;
      remoteFinalizeLabel: string;
      remoteFinalizeWarning: string;
      urlLabel: string;
      urlPlaceholder: string;
      generateQr: string;
      generatingQr: string;
      qrTitle: string;
      qrExpires(remaining: string): string;
      qrExpired: string;
      manualCodeLabel: string;
      copyLink: string;
      copiedLink: string;
      devicesTitle(count: number): string;
      noDevices: string;
      desktopSessionTag: string;
      currentSessionTag: string;
      revokeAll: string;
      revokeAllHint: string;
      revokeOne: string;
      cannotRevokeCurrent: string;
      desktopOnlyNote: string;
      loginTitle: string;
      loginSubtitle: string;
      desktopUseHereTitle: string;
      desktopUseHereBody: string;
      desktopCodeExpired: string;
      plaintextBlocked: string;
      codeLabel: string;
      codePlaceholder: string;
      loginButton: string;
      pairingInProgress: string;
      invalidCode: string;
      rateLimited(seconds: number): string;
      mobileStatusTitle: string;
      mobileInboxTitle: string;
      mobileProgressTitle: string;
      mobileSignOffTitle: string;
      mobileOutputHeading: string;
      mobileEventsHeading: string;
      mobileNoOutput: string;
      mobileDiffHeading(count: number): string;
      mobileShowDiff: string;
      mobileHideDiff: string;
      mobileDiffUnavailable: string;
      mobileRemoteFinalizeDisabled: string;
      mobileSignOut: string;
      mobileDecisionNote: string;
      mobileRetryNote: string;
      mobileModelLabel: string;
      mobileRetryButton: string;
      mobileApproveMerge: string;
      mobileReviseButton: string;
      mobileRevisePlaceholder: string;
      mobileNoActiveRun: string;
      mobileDesktopSettings: string;
    };
  };
  lab: {
    banner: string;
    launchWithLineup: string;
  };
  projectDefaults: {
    title: string;
    scope: string;
    description: string;
    budget: string;
    rolesTitle: string;
    provider: string;
    channel: string;
    model: string;
    effort: string;
    customModelOption: string;
    customModelInput: string;
    customModelTag: string;
    effortDefault: string;
    rolesNote: string;
    policyHelp: string;
    save: string;
    saving: string;
    loadFailed: string;
    worktreePresets: {
      title: string;
      note: string;
      sharedDirsLabel: string;
      sharedDirsHelp: string;
      copyFilesLabel: string;
      copyFilesHelp: string;
      copyFilesSecurityNote: string;
      candidatesLabel: string;
      applyRecommended: string;
      applySuccess: string;
      editableVenvWarning: (dirs: string) => string;
      missingPathsWarning: (paths: string) => string;
      legacyFallbackNote: string;
      save: string;
      saving: string;
      saved: string;
      loadFailed: string;
    };
  };
  glossary: {
    open: string;
    title: string;
    all: string;
    close: string;
    search: string;
    plain: string;
    pro: string;
    related: string;
    gotIt: string;
    empty: string;
  };
}

/** A milestone or task of the sign-off diff with its title, or the ID alone when it has no title. English stays ASCII. */
const planItemEn = (id: string, title: string): string => (title ? `${id} - ${title}` : `${id}`);
const planItemZh = (id: string, title: string): string => (title ? `${id} · ${title}` : `${id}`);

export const MESSAGES: Record<Locale, Messages> = {
  en: {
    approvalPolicy: APPROVAL_POLICY_EN,
    settings: SETTINGS_EN,
    palette: PALETTE_EN,
    landing: {
      unavailable: 'This place cannot be opened right now: {reason}. Staying at {parent}.',
      pendingSelection: 'Handle the pending decision first; the selected task will show afterwards',
      needs_local: 'Needs a local Studio connection',
      not_in_lab: 'Unavailable in Workflow Lab',
      stage_mismatch: 'Run stage has changed',
      no_decision: 'No decision is waiting',
      section_missing: 'Section is unavailable',
      item_missing: 'Item could not be found',
      timeout: 'Loading timed out',
      invalid_params: 'Invalid parameters',
      only_latest_failure: 'Only the latest failure is available',
    },
    docTitle: 'VibeBaton - Multi-Agent Workflow Canvas',
    header: {
      localConnected: 'Local mode',
      standaloneDemo: 'Standalone demo',
      languageAria: 'Interface language',
      guideButton: 'Guide',
      switchToLight: 'Switch to light theme',
      switchToDark: 'Switch to dark theme',
      soundButtonAria: 'Liquid sound effects settings',
      soundTitle: 'Interface sounds',
      soundToggleLabel: 'Sound effects',
      soundVolumeLabel: 'Volume',
      soundPreview: 'Preview',
      soundOn: 'On',
      soundOff: 'Off',
      modeReplay: 'Replay',
      lab: 'Workflow Lab',
      backToWorkbench: 'Back to workbench',
      projectDefaults: 'Project defaults',
    },
    tabs: {
      ariaLabel: 'Workspace views',
      canvas: 'Canvas',
      sidebar: 'Sidebar',
      inspector: 'Inspector',
    },
    splitPane: {
      sidebarHandleLabel: 'Resize sidebar',
      inspectorHandleLabel: 'Resize inspector',
      resizeHint: 'Double-click to reset the pane width.',
    },
    sidebar: {
      presetsTitle: 'Presets',
      nodePaletteTitle: 'Node palette',
      importExportTitle: 'Import / export',
      importButton: 'Import .baton.json',
      exportButton: 'Export JSON',
      shareButton: 'Share link',
      validationTitle: 'Validation',
      notValidated: 'Not validated',
      valid: 'Valid',
      validWithWarnings: (count) => `Valid - ${count} warnings`,
      invalidWithErrors: (count) => `Invalid - ${count} errors`,
      presetCounts: (nodes, edges) => `${nodes} nodes - ${edges} edges`,
      difficulty: {
        beginner: 'Beginner',
        intermediate: 'Intermediate',
        pro: 'Pro',
        expert: 'Expert',
        live: 'Live',
      },
      roleMustBeString: (index) => `nodes[${index}].role must be a string`,
      liveRunTitle: 'Live run workflow',
      liveRunHint: 'Click to view real milestones & tasks on canvas',
      liveRunTasks: (passed, total) => `${passed}/${total} tasks`,
      liveRunActiveBadge: 'Live sync',
    },
    transfer: {
      sectionTitle: 'Save, import & share',
      sectionSubtitle: 'A recipe (.baton.json) is the workflow itself, saved as a file or link. A run case (.baton-case.json) is a recorded run you can import and replay on the canvas.',
      recipeBadge: 'Recipe',
      caseBadge: 'Run case',
      importCard: {
        title: 'Import recipe or case',
        desc: 'Load a file or paste JSON or a recipe link.',
      },
      exportRecipeCard: {
        title: 'Export recipe',
        desc: 'Save or share the current workflow.',
      },
      exportCaseCard: {
        title: 'Export run case',
        desc: 'Create a replay case with sensitive details removed.',
      },
      importModal: {
        title: 'Import recipe or case',
        dropHint: 'Drop a .baton.json or .baton-case.json file here, or choose a file.',
        pasteLabel: 'Paste JSON or a recipe link',
        detectRecipe: 'Recipe detected',
        detectCase: 'Run case detected',
        invalid: 'Enter a valid recipe, case, or recipe link.',
        nodes: 'Nodes',
        edges: 'Edges',
        duration: 'Duration',
        tasks: 'Tasks',
        validationOk: 'Validation passed',
        validationFail: 'Validation failed',
        redactionClean: 'Redaction verified',
        redactionWarn: 'Review redaction',
        applyRecipe: 'Apply recipe to canvas',
        loadCase: 'Load & replay case',
        overwriteWarning: 'Continuing will replace the current canvas.',
        errors: {
          sizeLimit: 'Transfer payload exceeds the 4 MB size limit.',
          notTransfer: 'Enter a recipe, replay case, or recipe share link.',
          caseSchema: 'Case bundle must have schema_version baton-case/v1.',
          caseFields: 'Case bundle requires case_id, title, summary, and created_at strings.',
          caseTutorialFlag: 'isOfficialTutorial must be a boolean.',
          caseMeta: 'Case meta requires run metrics, models, stages, and billing.',
          caseRedaction: 'Case redaction_report requires all redaction counts and a clean flag.',
          caseTraceEmpty: 'Case trace must contain at least one event.',
          caseTraceEvent: 'Each trace event requires a numeric seq and timestamp, a kind, and replay fields.',
          unreachableNode: (id) => `Unreachable node '${id}'`,
          // English mirrors the validator's own wording, so English output is unchanged.
          graph: {
            notObject: (path) => `${path} must be a JSON object`,
            missingField: (path, name) => `${path} is missing required field '${name}'`,
            wrongType: (path, name, type) => `${path}.${name} must have type ${type}`,
            unknownNodeType: (type, path) => `Unknown node type '${type}' at ${path}.type`,
            badPosition: (path) => `${path}.position must have finite numeric x and y`,
            handlesNotStrings: (path) => `${path} handles must be strings`,
            maxLoopsNotInteger: (path) => `${path}.max_loops must be an integer`,
            noNodes: 'Workflow graph must contain at least one node',
            duplicateNode: (id) => `Duplicate node id '${id}'`,
            duplicateEdge: (id) => `Duplicate edge id '${id}'`,
            danglingSource: (edge, node) => `Edge '${edge}' has dangling source '${node}'`,
            danglingTarget: (edge, node) => `Edge '${edge}' has dangling target '${node}'`,
            noEntry: 'Workflow graph has no entry nodes',
            unboundedCycle: (path) => `Unbounded cycle without max_loops >= 1: ${path}`,
          },
        },
      },
      exportRecipeModal: {
        title: 'Export recipe',
        assurance: 'Contains the workflow structure and every node setting as shown on the canvas, including models and gate commands. No run records or project files. Check the JSON preview before sharing.',
        download: 'Download .baton.json',
        copyJson: 'Copy JSON',
        copyLink: 'Copy recipe link',
        copied: 'Copied to clipboard',
        previewToggle: 'JSON preview',
        counts: (nodes, edges) => `${nodes} ${nodes === 1 ? 'node' : 'nodes'} - ${edges} ${edges === 1 ? 'edge' : 'edges'}`,
        manualCopyHint: 'Copy the selected text below.',
      },
      exportCaseModal: {
        title: 'Export run case',
        titleLabel: 'Case title',
        includeReviews: 'Include sanitized review summaries',
        anonymize: 'Anonymize run ID',
        checklistTitle: 'Redaction checklist',
        secrets: 'Secrets redacted',
        paths: 'Paths anonymized',
        emails: 'Emails redacted',
        ips: 'Private IP addresses redacted',
        diffs: 'Raw diffs removed',
        stacks: 'Stack traces removed',
        verifiedClean: 'Redaction verified',
        notClean: 'Review redaction before sharing',
        download: 'Download .baton-case.json',
        copyJson: 'Copy case JSON',
        copied: 'Copied',
        defaultTitle: 'Run replay',
        previewReplay: 'Preview in replay player',
        loading: 'Preparing run case...',
        error: 'Could not prepare the run case.',
      },
      playback: {
        startPrefix: 'Start: ',
        switcherLabel: 'Choose a replay case',
        importAnother: 'Import another case',
        summaryPill: (elapsed, passed, total, { separator = ' | ', clean = true } = {}) =>
          [elapsed, `${passed}/${total} tasks`, clean ? 'sanitized replay' : 'review redaction'].join(separator),
      },
    },
    nodeTypes: {
      planner_node: 'Planner',
      router_node: 'Router',
      worker_node: 'Worker',
      gate_node: 'Gate',
      reviewer_node: 'Reviewer',
      merge_node: 'Merge',
      human_gate_node: 'Human gate',
    },
    nodeStates: {
      active: 'RUN',
      retrying: 'RETRY',
      escalated: 'ESC',
      passed: 'OK',
      failed: 'FAIL',
    },
    nodeCard: {
      parallelWorkersTitle: 'Parallel workers',
      microReview: 'Micro review',
      manual: 'Custom model',
    },
    liveClock: {
      live: 'LIVE',
      liveBadgeLabel: 'Live timer running',
    },
    attention: {
      humanAttentionRequired: 'Human attention required',
      waitingHuman: 'Human decision required',
      readyForFinalGate: 'Ready for final gate',
      failed: 'Run failed',
      paused: 'Run paused',
      longCooldown: 'Provider quota cooldown',
      approve: 'Approve',
      reject: 'Reject',
      resume: 'Resume',
      viewBattleReport: 'View Battle Report',
      enableDesktopAlerts: 'Enable desktop alerts',
      notificationsEnabled: 'Desktop alerts enabled',
      notificationsBlocked: 'Desktop alerts blocked',
      dismiss: 'Dismiss',
      rejectNotePlaceholder: 'Reason for rejection',
      fallbackDetails: {
        waiting_human: 'The run is waiting for a human decision.',
        ready_for_final_gate: 'All milestones passed and the run is ready for final review.',
        failed: 'The run stopped because of an error.',
        paused: 'The run is paused.',
        long_cooldown: 'A task is waiting for its provider quota to recover.',
      },
      docTitlePrefix: '[! ',
      badges: {
        waiting_human: 'Human decision',
        ready_for_final_gate: 'Final gate',
        failed: 'Failed',
        paused: 'Paused',
        long_cooldown: 'Quota cooldown',
      },
    },
    playback: {
      scenarioAria: 'Scenario',
      scenarios: {
        happy_path: 'Happy path',
        gate_retry: 'Gate retry',
        escalate: 'Escalate',
      },
      scenarioModeBadge: 'Dry-run script',
      scenarioDescriptions: {
        happy_path: 'Rehearses a smooth pass where coding and checks succeed on the first try (read-only preview, uses no quota).',
        gate_retry: 'Rehearses a failed check on attempt 1 so you can see the automatic fix-and-retest loop.',
        escalate: 'Rehearses a tough review finding on attempt 1 so you can see the task handed off to a stronger model.',
      },
      scenarioUnsupported: {
        gate_retry: (presetName) => `"${presetName}" has no failed-check retry loop, so it follows the same path as Happy path.`,
        escalate: (presetName) => `"${presetName}" has no reviewer escalation step, so it follows the same path as Happy path.`,
      },
      switchScenarioPreset: (presetName, scriptLabel) => `Switch to "${presetName}" to preview ${scriptLabel}`,
      replayButton: 'Stage 1 real-run replay (60x)',
      replayTitle: 'VibeBaton\'s real record of building its own Stage 1: 107 minutes replayed at 60x',
      exitReplay: 'Exit replay',
      play: 'Play',
      pause: 'Pause',
      stepBack: 'Step back',
      stepForward: 'Step forward',
      reset: 'Reset playback',
      speedAria: (speed) => `Playback speed ${speed}x`,
      stepCount: (step, total) => `Step ${step} / ${total}`,
      ready: 'Ready',
      waitValidation: 'Rehearsal starts once the workflow passes validation',
      traceKinds: {
        node_started: 'Node started',
        node_completed: 'Node completed',
        node_failed: 'Node failed',
        edge_traversed: 'Edge traversed',
        loop_limit_reached: 'Loop limit reached',
        graph_completed: 'Workflow completed',
        graph_halted: 'Workflow halted',
      },
    },
    inspector: {
      asideAria: 'Workflow inspector',
      tablistAria: 'Workflow inspector views',
      tabInspector: 'Inspector',
      tabTrace: 'Rehearsal & replay trace',
      detailsId: 'ID',
      detailsName: 'Name',
      detailsDifficulty: 'Difficulty',
      detailsDescription: 'Description',
      detailsNodes: 'Nodes',
      detailsEdges: 'Edges',
      emptyHint: 'Click a node or edge on the canvas to edit its name, role, model and loop limit.',
      nodeHeadingPrefix: 'Node',
      edgeHeadingPrefix: 'Edge',
      fields: {
        label: 'Label',
        role: 'Role',
        provider: 'Provider',
        model: 'Model',
        maxLoops: 'Max loops',
        sourceHandle: 'Route condition (source handle)',
        sourceHandlePlaceholder: 'e.g. pass, fail, critical',
        targetHandle: 'Target handle',
        targetHandlePlaceholder: 'usually in',
      },
      saveHotReload: 'Save to baton.toml (Hot-Reload)',
      canvasImmediateNote: 'Edits here change only this Lab recipe, not your project. To change each role\'s default model, go to Settings > Project.',
      demoHotSwapHintPrefix: 'Run ',
      demoHotSwapHintSuffix: ' locally to hot-swap models',
      traceTitle: 'Trace',
      traceAria: 'Simulation trace',
      noTrace: 'No trace yet.',
      liveSectionAria: 'Live run',
      liveTitle: 'Live run',
      reconnecting: 'reconnecting...',
      runSyncing: 'Loading selected run...',
      runSyncFailed: 'Selected run failed to load. Refresh or choose another run.',
      runHistoryLabel: 'Run history',
      runHistoryOption: (id, status, passed, total, elapsed) => `${id} - ${status} (${passed}/${total} - ${elapsed})`,
      stageTimingTitle: 'Stage timing',
      modelRuntimeTitle: 'Model runtime',
      billingTitle: 'Token usage & cost',
      billingTotalCost: (usd) => `Total cost ${usd}`,
      billingTokens: (prompt, completion, cached) => `Prompt ${prompt} - Completion ${completion} - Cached ${cached}`,
      billingPerModel: (prompt, completion) => `Prompt ${prompt} - Completion ${completion}`,
      billingExactBadge: 'Exact billing',
      billingNotReported: 'Not reported',
      billingCoverage: (reported, total) => `${reported} of ${total} calls reported usage`,
      totalElapsed: (elapsed) => `Total: ${elapsed}`,
      estimatedTag: 'est.',
      callCount: (count) => `${count} calls`,
      avgDuration: (avg) => `avg ${avg}`,
      taskDetailHint: 'Click any task row to inspect gates, files, and audit logs',
      taskDetailTitle: 'Task audit details',
      taskDetailModel: 'Assigned model',
      taskDetailDuration: 'Duration',
      taskDetailCounters: (heal, reject, escalated) => `Fixed and retried itself ${heal} - Sent back by review ${reject} - Handed to a stronger role ${escalated}`,
      taskDetailFiles: 'Files it may change',
      taskDetailLastError: 'Latest error',
      taskDetailEvents: 'Events of this task',
      taskDetailNoEvents: 'No events recorded for this task yet.',
      startRealRun: 'Go to Guided mode to start a run',
      battleReport: 'Battle Report',
      pauseRun: 'Pause',
      resumeRun: 'Resume',
      decisionNote: 'Decision note (optional)',
      approve: 'Approve',
      reject: 'Reject',
      tasksAria: 'Run tasks',
      table: {
        id: 'ID',
        title: 'Title',
        tier: 'Tier',
        status: 'Status',
        assignee: 'Assignee',
      },
      noTasks: 'No tasks yet.',
      noRuns: 'No runs yet.',
      runStatuses: {
        PLANNING: 'Planning',
        IN_PROGRESS: 'In progress',
        REVIEWING: 'Reviewing',
        GATE_CHECKING: 'Gate checking',
        COOLDOWN: 'Quota cooldown',
        RUNNING: 'Running',
        PAUSED: 'Paused',
        WAITING_HUMAN: 'Waiting for human',
        READY_FOR_FINAL_GATE: 'Ready for final gate',
        COMPLETED: 'Completed',
        FAILED: 'Failed',
        HALTED: 'Halted',
        SUPERSEDED: 'Superseded',
        SKIPPED: 'Skipped',
        IDLE: 'Idle',
        PASSED: 'Passed',
        PENDING: 'Pending',
        REJECTED: 'Rejected',
        CANCELLED: 'Cancelled',
        ESCALATED: 'Escalated',
        UNKNOWN: 'Unknown',
      },
      eventLogTitle: 'Event log',
      eventLogAria: 'Run event log',
      mergeConflictEventKinds: {
        merge_conflict_detected: 'Merge conflict detected',
        merge_conflict_resolved: 'Merge conflict resolved',
        merge_conflict_failed: 'Merge conflict resolution failed',
      },
      noEvents: 'No events yet.',
      originalNote: 'Original note',
      planningStageLabel: '01_PLAN',
      panelStageLabel: 'Specialist panel',
      liveGraphNodes: {
        specialist: 'Specialist',
        synthesizer: 'Synthesizer',
      },
      modalReportTitle: 'Battle Report',
      reportRendered: 'Rendered',
      reportRaw: 'Raw Markdown',
      reportCopy: 'Copy Markdown',
      copiedInline: 'Copied',
      rfcSourceLegend: 'RFC source',
      rfcMarkdownOption: 'RFC markdown',
      rfcRepoPathOption: 'Repo path',
      rfcMarkdownAria: 'RFC markdown',
      rfcRepoPathAria: 'Repo path',
      runModeLabel: 'Mode',
      runModes: {
        overnight: 'overnight',
        interactive: 'interactive',
      },
      cancel: 'Cancel',
      startRun: 'Start run',
      errors: {
        enterRelativePath: 'Enter a path relative to the repository.',
      },
      modalCloseAria: 'Close dialog',
    },
    toasts: {
      imported: (name) => `Imported ${name}`,
      loadedShared: (name) => `Loaded shared recipe: ${name}`,
      invalidShared: (reason) => `Invalid shared recipe link: ${reason}`,
      shareCopied: 'Shareable link copied to clipboard',
      shareUpdatedBar: 'Shareable URL updated in address bar',
      replayLoaded: 'Stage 1 Real Run (v0.2.0 - 107m @ 60x) loaded',
      unknownPreset: (id) => `Unknown preset '${id}'`,
      savedRole: (role, model) => `Saved ${role} -> ${model} (hot-reloaded)`,
      reportCopied: 'Battle report copied to clipboard',
    },
    quickStart: {
      title: 'Quick start & tutorial',
      subtitle: 'VibeBaton has a team of models build software as a relay: settle the plan in Blueprint, let it build, then you sign off and merge. This is the Lab: everything here is a simulation and never touches your project. To do real work, use Back to workbench in the header.',
      tablistAria: 'Guide sections',
      tabQuickStart: 'Quick start',
      tabLegend: 'Legend & shortcuts',
      tabTutorial: 'Tutorial',
      steps: {
        tryStarterTitle: 'Play the Starter 2-Tier Flow simulation',
        tryStarterDesc: 'Switch the canvas to the minimal OpenCode Go two-tier workflow and play one run that goes smoothly.',
        watchReplayTitle: 'Watch a real development replay (60x)',
        watchReplayDesc: 'The real record of VibeBaton building itself: 3 milestones, gate catches and one escalation.',
        inspectNodeTitle: 'Inspect and edit a worker node',
        inspectNodeDesc: 'Select a worker node on the canvas and change its tool and model on the right. Share the edited workflow with Export recipe on the left.',
      },
      tutorialChapters: [
        {
          title: '1. Plain-language architecture (the relay race)',
          summary: 'VibeBaton passes work down a relay. Each tier of models takes the part it is suited to.',
          points: [
            'L0 (You + Architect): Settle the requirements and check commands in Blueprint, then read the battle report in Sign-off and decide whether to merge to main.',
            'L1 (Planner & Milestone Reviewer): Splits the RFC into ordered milestones and verifies every milestone integration.',
            'L2 (Core work & per-task review): Takes the core tasks, picks up L3 tasks that escalate after getting stuck, and reviews the code of each routine task.',
            'L3 (OpenCode Go Workers): Runs routine modules fast in parallel using isolated Git worktrees and file whitelists.',
            'Mechanical gate: Free local tests and static checks catch basic mistakes first; only then does L2 review the work.',
          ],
        },
        {
          title: '2. Your first real run in the workbench',
          summary: 'Real work happens in the workbench in three steps: Blueprint, Build, Sign-off. Use Back to workbench in the header to begin.',
          points: [
            'Blueprint: pick the project folder and connect an AI tool, talk the goal through with the architect model (or paste a finished RFC), check the team and budget, then click Confirm Blueprint & start building.',
            'Build: the task map updates as work progresses; click any step to see what happened there. You are alerted when a decision needs you.',
            'Sign-off: read the battle report and changed files, then Approve & merge or Request changes. After merging you can still roll back until the main branch gets a new commit.',
          ],
        },
        {
          title: '3. Beginner FAQ & troubleshooting',
          summary: 'The most common questions when you start out.',
          points: [
            'Q: How does the Lab canvas relate to real runs? The Lab only simulates and never runs anything; the task map of a real run is on the Build page of the workbench. To reuse a Lab lineup, click Launch with this lineup in the banner.',
            'Q: How do I spend the least? In the Blueprint launch bar, click Change project defaults and set the budget profile to Eco. You can rehearse first in the Lab with Starter 2-Tier Flow or OpenCode Go Bulk Factory.',
            'Q: What happens on 429 rate limits or timeouts? Only that provider pauses in cooldown while sibling workers continue and stuck tasks auto-escalate.',
            'Q: Is my main branch safe overnight? Yes - work happens inside isolated Git worktrees on dev and awaits human final approval.',
          ],
        },
      ],
      legendTiersTitle: 'Tier roles & responsibilities',
      legendTiers: [
        { key: 'L0', name: 'L0 - brainstorm & Sign-Off', desc: 'Interactive specification alignment and final human gate.' },
        { key: 'L1', name: 'L1 - planner & milestone gate', desc: 'Decomposes RFC into a milestone DAG and audits final delivery.' },
        { key: 'L2', name: 'L2 - critical & micro review', desc: 'Handles core architecture tasks, escalations, and per-task code review.' },
        { key: 'L3', name: 'L3 - parallel bulk workers', desc: 'Runs high-concurrency routine implementation tasks via OpenCode Go.' },
        { key: 'GATE', name: 'Mechanical gate', desc: 'Runs deterministic unit tests & lint checks before spending review quota.' },
        { key: 'MERGE', name: 'Milestone merge', desc: 'Verifies file whitelists and squash-merges completed worktrees.' },
      ],
      legendEdgesTitle: 'What the edge colours mean',
      legendEdges: [
        { tone: 'normal', name: 'Forward / pass', desc: 'Normal forward handoff (labeled pass or approve; blue pulse while active, neutral once traversed).' },
        { tone: 'retry', name: 'Self-heal / minor fix', desc: 'Sent back for rework when a check fails or review rejects (labeled fail, reject, or minor_fix); the Max loops set on the retry edge itself caps the rounds; if the edge has none, the setting on a node in the loop applies.' },
        { tone: 'escalate', name: 'Circuit-breaker escalate', desc: 'Escalation handoff path (labeled escalate) handing stuck L3 tasks to L2 specialists.' },
      ],
      shortcutsTitle: 'Shortcuts & tips',
      shortcuts: [
        { keys: 'Space', desc: 'Play or pause simulation playback' },
        { keys: 'Left / Right', desc: 'Step backward or forward one frame' },
        { keys: 'Delete / Backspace', desc: 'Remove selected canvas node or edge' },
        { keys: 'Ctrl / Cmd + K', desc: 'Open the command palette to search pages and actions (anywhere)' },
        { keys: 'Alt + T', desc: 'Toggle Term Lens (anywhere)' },
      ],
      dontShowAgain: "Don't open automatically when I enter the Lab",
      getStarted: 'Get started',
    },
    tour: {
      startTourButton: 'Start tour',
      startTourBanner: 'Follow the highlights for a 1-minute look around the Lab.',
      stepProgress: (current, total) => `Step ${current} / ${total}`,
      next: 'Next',
      prev: 'Back',
      skip: 'Skip',
      finish: 'Finish',
      clickHint: 'Click the highlight or Next to continue; try things out after the tour.',
      steps: {
        'live-run-card': {
          title: 'Live run workflow',
          description: 'Follow the selected run and its milestones on the canvas.',
          hint: 'Click the live run card to open its workflow.',
        },
        'budget-profile': {
          title: 'Budget profile',
          description: 'Set cost and reasoning preferences for local runs.',
          hint: 'Compare Eco, Balanced, and Max Quality.',
        },
        'recipe-plaza': {
          title: 'Recipe Plaza',
          description: 'Browse workflow presets by project type or local readiness.',
          hint: 'After the tour, click a preset to load it onto the canvas.',
        },
        'canvas-workspace': {
          title: 'Canvas and playback',
          description: 'View and edit the workflow graph and play a simulation with the playback bar below.',
          hint: 'After the tour, select a node or try the playback bar.',
        },
        'demo-playback': {
          title: 'Real development replay',
          description: 'Even offline, watch the real record of VibeBaton building itself.',
          hint: 'After the tour, use Replay to load the record, then step through its events.',
        },
        'inspector-live-tab': {
          title: 'Rehearsal & replay trace',
          description: 'Lists each event in the replay; click one to jump to that step. Real runs are on the Build page of the workbench.',
          hint: 'After the tour, click this tab to see the trace.',
        },
        'start-real-run-btn': {
          title: 'Start a run',
          description: 'Runs start in Guided mode, which shows the team, flow and budget for you to confirm before anything starts.',
          hint: 'Click the button to go to Guided mode.',
        },
        'header-controls': {
          title: 'Header',
          description: 'Go back to the workbench, reopen the guide, look up the glossary, open the command palette (Ctrl+K) or toggle Term Lens. Language, theme and sound are in Settings.',
          hint: 'Click Guide any time to return to this guide.',
        },
      },
    },
    tutorialDiagrams: {
      relayCaption: 'The four-tier relay from planning to final approval.',
      relayAria: 'The user sets the goal, the planner defines tasks, OpenCode Go workers implement them, and mechanical checks and code review precede final user approval.',
      guidedFlowCaption: 'From blueprint to sign-off merge.',
      guidedFlowAria: 'Settle the plan and team in Blueprint, confirm to start building, follow progress on the task map, then read the battle report and decide whether to merge.',
      sandboxCaption: 'Parallel worktrees and path whitelist checks protect the main branch.',
      sandboxAria: 'Workers edit in isolated Git worktrees. The path whitelist guard reverts out-of-scope changes, and merges to the main branch require final approval.',
      l0User: 'L0 (user)',
      l1Planner: 'L1 planner',
      l3Workers: 'L3 OpenCode Go workers',
      mechanicalGate: 'Mechanical gate',
      l2Reviewer: 'L2 reviewer',
      finalMerge: 'L0 final merge',
      budgetRecipe: 'Blueprint + team',
      wizardGuards: 'Confirm and build',
      liveSync: 'Build: task map',
      bilingualReport: 'Report + sign-off merge',
      worktrees: 'Isolated Git worktrees',
      whitelistRevert: 'Path whitelist revert',
      mainBranch: 'Protected main branch',
    },
    recipePlaza: {
      title: 'Recipe Plaza',
      filters: {
        all: 'All',
        ready_on_host: 'Ready on host',
        same_family: 'Single vendor',
        bulk_batch: 'Bulk batch',
        small_project: 'Small project',
        audit: 'Audit',
        panel: 'Panel & execute',
      },
      hostReady: 'Ready on host',
      hostMissing: 'Missing on host',
      costTiers: { low: 'Low cost', medium: 'Medium cost', high: 'High cost' },
    },
    budgetProfile: {
      label: 'Budget profile',
      options: {
        eco: { label: 'Eco', tooltip: 'Favor lower-cost models and reasoning settings.' },
        balanced: { label: 'Balanced', tooltip: 'Balance cost and reasoning effort across tasks.' },
        max_quality: { label: 'Max quality', tooltip: 'Favor the strongest available models and highest reasoning effort.' },
      },
    },
    pricing: {
      title: 'Model pricing',
      openButton: 'Model pricing',
      syncButton: 'Sync official prices',
      lastSynced: 'Last synced',
      neverSynced: 'Never synced',
      autoSyncEvery24h: 'Auto-sync every 24 hours',
      stale: 'Cache is stale',
      syncing: 'Syncing prices...',
      syncFailed: 'Could not sync official prices',
      columns: {
        model: 'Model',
        source: 'Source',
        input: 'Input',
        cached: 'Cached input',
        output: 'Output',
        actions: 'Actions',
      },
      unit: 'USD / 1M tokens',
      sourceCustom: 'Custom',
      sourceOfficialCache: 'Official cache',
      sourceBuiltin: 'Built-in',
      edit: 'Edit',
      save: 'Save',
      cancel: 'Cancel',
      resetToOfficial: 'Reset to official',
      invalidNumber: 'Enter a finite, non-negative number.',
      saved: 'Prices saved',
      saveFailed: 'Could not save custom prices',
      close: 'Close',
      searchLabel: 'Search models',
      searchPlaceholder: 'Search model name, e.g. claude, gemini, gpt...',
      clearSearch: 'Clear',
      searchCount: (shown, total) => (shown === total ? `${total} models` : `Showing ${shown} of ${total}`),
      noMatches: 'No models match your search.',
      previousPage: 'Previous page',
      nextPage: 'Next page',
      pricePage: (page, total) => 'Page ' + page + ' of ' + total,
    },
    nodeReadiness: {
      statuses: { ready: 'Ready', cooldown: 'Cooldown', missing: 'Missing' },
      doctorButton: 'Test connection (5s)',
      demoResultNote: 'Demo mode: simulated result',
      doctorTimeout: 'Probe timed out after 5 seconds.',
      latency: (milliseconds) => `${milliseconds} ms latency`,
      installHint: 'Setup hint',
      dshInstallHint: 'Install the DeepSeek Harness CLI and configure your DeepSeek Harness Gateway Key.',
      pinModelOverride: 'Pin model override',
    },
    credentials: {
      title: 'Credentials setup',
      keyLabels: {
        GEMINI_API_KEY: 'Gemini API Key',
        DEEPSEEK_API_KEY: 'DeepSeek API Key (DeepSeek Harness)',
        OPENAI_API_KEY: 'OpenAI API Key',
        OPENCODE_API_KEY: 'DeepSeek Harness Gateway Key',
        ANTHROPIC_API_KEY: 'Anthropic API Key',
        CLAUDE_CODE_OAUTH_TOKEN: 'Claude Code token (from claude setup-token)',
        VIBEBATON_ASSISTANT_API_KEY: 'Assistant API Key (HTTP endpoint)',
      },
      save: 'Save',
      clear: 'Clear',
      help: 'Kept on this computer only, never in a repository; after saving only a masked value is shown. Check sends one read-only request and uses no chat quota.',
      notSet: 'Not set',
      fromEnv: 'Set by an environment variable',
      savedAs: 'Saved',
      set: 'Set',
      replace: 'Replace',
      cancel: 'Cancel',
      placeholder: 'Paste the key or token',
      savedToast: 'Credential saved',
      clearedToast: 'Credential cleared',
      check: 'Check',
      checking: 'Checking...',
      verify: {
        valid: 'Valid',
        invalid: 'Invalid: check that the key is correct and still active',
        unknown: 'Could not confirm',
        not_set: 'Not set',
        unsupported: 'This key cannot be checked online',
      },
      reasons: {
        network: 'Service unreachable; check your network or proxy',
        rate_limited: 'Rate limited, try again later',
        unexpected_status: 'Unexpected response',
        workspace_required: 'The key was accepted, but calls must name a workspace. Enter the Anthropic workspace ID below, then check again',
        no_endpoint: 'No HTTP endpoint is set for the assistant',
      },
      workspace: {
        label: 'Anthropic workspace ID',
        help: 'Needed only for an organization-scoped Anthropic key. Copy it from the ID column on the Workspaces page of the Claude Console. Stored on this device and sent only to api.anthropic.com.',
        placeholder: 'For example, wrkspc_...',
        saved: 'Workspace ID saved',
        cleared: 'Workspace ID cleared',
      },
    },
    wizard: {
      fields: {
        goal: 'Goal',
        constraints: 'Constraints',
      },
      readinessScore: (score) => `Readiness Score - ${score}/100`,
      warnings: {
        title: 'Warnings',
        missingSections: 'Missing RFC sections',
        missingVerificationCommand: 'Add a verification command to check the run automatically.',
        unsafeForOvernight: 'Resolve the RFC readiness issues before starting an overnight run.',
        ambiguityMarker: (marker) => `Replace the ambiguous marker "${marker}" with a concrete requirement.`,
        questionInHeading: 'Rewrite the question in the RFC heading as a clear requirement.',
        shortGoal: 'Write a goal of at least 40 characters.',
        unnumberedAcceptance: 'Number the acceptance criteria.',
      },
      runModes: { overnight: 'Overnight', interactive: 'Interactive' },
    },
    guided: {
      m3: GUIDED_M3_EN,
      limits: {
        title: 'Run limits',
        none: 'No limits',
        unavailable: 'Could not read the project run limits.',
        description: 'A run pauses and waits for you when it reaches a limit. Changes apply the next time a run starts or resumes.',
        fields: {
          max_invocations: 'Model invocations',
          max_model_minutes: 'Model working minutes',
          max_reported_cost_usd: 'Reported cost limit (USD)',
        },
        costHint: '0 or empty means no limit. Only cost that models report is counted; an invocation that reports no cost adds nothing.',
        save: 'Save run limits',
        saved: 'Run limits saved.',
        invalidWhole: (field) => `${field} must be a whole number, 0 or more.`,
        invalidNumber: (field) => `${field} must be a number, 0 or more.`,
        value: {
          max_invocations: (n) => `${n} ${n === 1 ? 'invocation' : 'invocations'}`,
          max_model_minutes: (n) => `${n} model min`,
          max_reported_cost_usd: (usd) => `${usd} reported cost`,
        },
        usage: {
          max_invocations: (used, max) => `${used} of ${max} invocations`,
          max_model_minutes: (used, max) => `${used} of ${max} model minutes`,
          max_reported_cost_usd: (used, max) => `${used} of ${max} reported cost`,
        },
        unreported: (n) => `${n} ${n === 1 ? 'invocation' : 'invocations'} without reported cost`,
        badge: 'Limit reached',
        pause: {
          max_invocations: (used, max) => `Paused at the invocation limit: ${used} of ${max} invocations used.`,
          max_model_minutes: (used, max) => `Paused at the model time limit: ${used} of ${max} model minutes used.`,
          max_reported_cost_usd: (used, max) => `Paused at the reported cost limit: ${used} of ${max} reported cost used.`,
        },
        resume: {
          max_invocations: (n) => `Resume and allow ${n} more ${n === 1 ? 'invocation' : 'invocations'}`,
          max_model_minutes: (n) => `Resume and allow ${n} more model minutes`,
          max_reported_cost_usd: (usd) => `Resume and allow ${usd} more reported cost`,
        },
        resumeRemoved: 'Resume (limit removed)',
      },
      workbench: {
        stepsAria: 'Guided steps',
        waitingForRun: 'Starting the build. The task map appears as soon as the plan is ready...',
        nodeHint: 'Read-only map: click any step or line to see what happened there.',
        pausedBanner: 'The run is paused. Resume where it stopped, or stop the run and replan from the blueprint.',
        executorRecoveredBanner: 'The background executor exited unexpectedly. The run was paused with its progress kept; resume when ready.',
        archivedNotice: 'Archived (read-only)',
        resumeRun: 'Resume run',
        currentTeamPrefix: 'Current team:',
      },
      steps: [
        { title: 'Blueprint', hint: 'Describe what you want to build and shape the plan with the architect model.' },
        { title: 'Build', hint: 'Watch the models plan, write, test, and review each task.' },
        { title: 'Sign-Off', hint: 'Review the result and decide whether it lands on your main branch.' },
      ],
      setup: {
        pickFolder: 'Choose project folder',
        applyPath: 'Open',
        resetPath: 'Reset',
        pathPlaceholder: 'Or paste a folder path and press Enter',
        currentFolder: 'Current project folder',
        browsing: 'Opening folder picker...',
        switchingFolder: 'Switching project folder and scanning tools...',
        initializingGit: 'Turning on version history...',
        gitReady: 'Version history is on. Every change can be reviewed and undone.',
        gitMissing: 'This folder does not track version history yet. Turn it on so every change can be undone.',
        initGit: 'Turn on version history',
        firstCommitMissing: 'This project has no first save point yet, and the build starts from one. The button below creates an empty first save point; your files are not added or changed.',
        createFirstCommit: 'Create first save point',
        creatingFirstCommit: 'Creating the first save point...',
        firstCommitDone: 'First save point created.',
        continueNeedsHistory: 'Finish setting up version history above first; the build needs it to start.',
        nextStepNote: "Once the blueprint takes shape in the next step, a workflow and team are recommended for the project's size; you can then change any role's model below the chat, or load a saved team.",
        scanClis: 'Scan AI coding tools',
        aiTools: 'AI coding tools',
        checkingStatus: 'Checking',
        rescan: 'Rescan',
        scanning: 'Scanning this computer...',
        scanSummary: (ready, total) => `${ready}/${total} ready`,
        filterAll: 'All',
        filterReady: 'Ready',
        filterNeedsSetup: 'Needs setup',
        install: 'Install',
        installing: 'Installing...',
        installConsent: 'Allow VibeBaton to run this install command:',
        login: 'Sign in',
        openingLogin: 'Opening sign-in...',
        needsLogin: 'Sign-in needed',
        ready: 'Ready',
        loginUnverified: 'Login unverified',
        loginUnverifiedForTool: (tool) => `${tool}: Login unverified`,
        missing: 'Not installed',
        keysMissing: 'Key missing',
        keysJoiner: 'or',
        downloadPrereq: (name) => `Download ${name}`,
        installPrereq: (name) => `Install ${name}`,
        prereqInstallNote: 'Running it accepts the package license terms. The system may ask for permission',
        prereqRestartNeeded: 'Installed, restart Studio to use it',
        tiers: { official: 'Official', community: 'Community' },
        lineupReady: 'Your lineup is ready.',
        lineupMissing: 'Install or sign in to at least one AI coding tool to build a lineup.',
        presetAllProvider: (provider) => `All ${provider}`,
        customizeRoles: 'Customize roles',
        hideCustomizeRoles: 'Hide role editor',
        resetLineup: 'Reset to recommended',
        customBadge: 'Customized',
        useLineup: 'Continue to Blueprint',
        useCustomLineup: 'Continue with this team',
        savedProfilesTitle: 'Saved lineups',
        saveProfilePlaceholder: 'Name this lineup (e.g. Ultra + Codex)',
        saveProfileButton: 'Save lineup',
        savingProfile: 'Saving...',
        profileSaved: (name) => `Saved lineup "${name}".`,
        profileApplied: (name) => `Applied saved lineup "${name}".`,
        deleteProfileAria: (name) => `Delete saved lineup ${name}`,
        lastUsedBadge: 'Last used',
        lastUsedNamedBadge: (name) => `Last Used: ${name}`,
        installedDone: 'Installed and rescanned.',
        folderSelected: 'Project folder updated.',
        gitEnabledDone: 'Version history turned on.',
        effortUnverified: 'Unverified',
        effortUnverifiedTitle: 'No tool or provider data confirms these levels; they are a safe default.',
        savedTeamCorrected: (changes) => `Some saved thinking-effort settings were not offered by their tool and were changed: ${changes}.`,
        apiKeysTitle: 'API keys (optional)',
        apiKeysSummary: (configured, total) => `${configured}/${total} configured`,
        apiKeysShow: 'Configure API keys',
        apiKeysHide: 'Hide API keys',
        apiKeysNote: 'Want to run models with an API key (Gemini, DeepSeek, OpenAI, Anthropic) instead of signing in to CLIs? Paste it here - stored locally on this computer only.',
        apiKeyPlaceholder: 'Paste API key...',
        apiKeySaving: 'Saving & rescanning...',
        apiKeySaved: 'API key updated and team rescanned.',
        apiKeyEnvSource: 'Environment',
        apiKeyMissing: 'Not set',
        needsApiKeyForTeam: (envKey) => `Installed, but ${envKey} is missing: add it in Settings > Tools & services to use it in your team.`,
        configureApiKeyAction: 'Set API key',
        teamNeedsApiKeyNote: (names, keys) => `${names} installed, but ${keys} is missing: add it in Settings > Tools & services to use it in your team.`,
        syncModels: 'Check latest models',
        syncingModels: 'Checking models...',
        modelsSyncedDone: (added) => (added > 0 ? `Catalog synced (${added} new models added).` : 'Model catalog is up to date.'),
        modelsDailyHint: 'Auto-checks daily; retired models are removed automatically.',
        modelsSyncFailed: 'Could not refresh the model list right now. Showing the last saved list; it will retry every hour.',
        providerColumnLabel: 'Provider',
        modelColumnLabel: 'Model',
        effortColumnLabel: 'Thinking effort',
        modelGroupLatest: 'Latest recommended',
        modelGroupLegacy: 'More models',
        effortUnsupported: 'This tool does not let you adjust thinking effort.',
        speedFast: 'Fast',
        speedFastHint: 'About 2x faster replies; uses more of your plan quota.',
      },
      brainstorm: {
        openTitle: 'Tell me in one sentence what you want to make',
        openHint: 'No need to have it all worked out. I will ask one short question at a time.',
        examplesTitle: 'Or start from an example:',
        moreExamples: 'More ideas',
        inputPlaceholder: 'For example: add a button that exports the order list to a spreadsheet',
        inputHint: 'Enter to send, Shift+Enter for a new line',
        send: 'Send',
        notSure: "I'm not sure, you decide",
        typewriter: 'Typing effect',
        restart: 'Start over',
        restartConfirm: 'Clear this conversation and the blueprint draft?',
        restartConfirmBody: 'This cannot be undone. Runs already in progress are not affected.',
        restartConfirmAction: 'Clear and start over',
        waitUnderstanding: 'Reading your idea...',
        waitDrafting: 'Updating the blueprint, this usually takes 10-40 seconds...',
        waitSlow: 'Taking longer than usual, still working on it...',
        blueprintTitle: 'Blueprint',
        emptyCard: 'Your blueprint lights up here, item by item, as we talk.',
        progress: (clear, total) => `Clear: ${clear}/${total}`,
        progressAssumed: (count) => `, ${count} picked by the AI for you`,
        items: {
          what: 'What to make',
          who: 'Who it is for',
          scope: 'How far this round goes',
          limits: 'What must not change',
          done: 'How we know it is done',
        },
        statuses: { clear: 'Clear', assumed: 'Picked by the AI for you', open: 'Not discussed yet' },
        editItem: 'Change',
        editPrefill: (item) => `About "${item}", I want to change it to: `,
        assumptionsTitle: 'The AI picked these for you. Check them before you start; to change one, click Change on that item above.',
        notReadyMissing: (items) => `Still to talk about: ${items}.`,
        notReadyCheck: 'One thing is missing: a way to check the work is done, such as a test command. Tell the AI how you would check it, or let it pick one.',
        notReadyLineup: 'Connect an AI tool in Workspace before starting.',
        offlineNotice: 'No AI tool answered, so this blueprint was put together from your own words. Connect a tool in Workspace to get follow-up questions.',
        liveFailed: (reason) => `The AI did not answer this time, so this draft was put together from your own words. Reason: ${reason}`,
        retry: 'Try again',
        confirmLaunch: 'Confirm Blueprint & start building',
        launching: 'Starting the build...',
        showRfc: 'Show technical document',
        hideRfc: 'Hide technical document',
      },
      crossReview: {
        switchLabel: 'Cross-review',
        ineligibleReasons: {
          single_model: 'Cross-review needs at least two different models. Change the model of one specialist above.',
          too_many_models: 'Cross-review supports up to three distinct models.',
          ineligible: 'Cross-review needs a ready synthesizer and two or three different models.',
        },
        title: 'Enable cross-review',
        seats: 'Specialists',
        synthesizer: 'Synthesizer',
        plannedCallsChange: (before, after) => `Planned calls ${before} -> ${after}`,
        limitsInEffect: 'Run limits',
        costNote: "Each model reads the other specialists' reports once more, which uses more tokens or subscription quota.",
        confirmEnable: 'Confirm enable',
        cancel: 'Cancel',
        planChanged: 'The cross-review plan changed. Confirm the updated plan to continue.',
        endorse: 'Endorse',
        challenge: 'Challenge',
        notReviewed: 'Not reviewed',
        codeContentUnverified: 'Code content unverified',
        synthesizerVerdict: 'Synthesizer verdict',
      },
      pasteRfc: {
        title: 'Already have a written plan (an RFC)? Paste it here',
        editTitle: 'Edit the existing plan (RFC) directly',
        hint: 'Paste or type the whole document, or drop a .md or .txt file onto the box. It is checked as you go; no chat needed.',
        switchToPaste: 'Paste an RFC instead',
        switchToEdit: 'Edit the RFC directly',
        switchToChat: 'Describe it in a chat instead',
        previewTitle: 'Preview',
        previewEmpty: 'Your document shows here as you paste or type it.',
        reviewDraftLaunch: 'Prepare to launch this draft',
        recommending: 'Working out the team for this document...',
        recommendFailed: 'Could not work out the team for this document.',
        retry: 'Try again',
        dropTooLarge: 'This file is too large. Drop a text file under 256 KB.',
        dropNotText: 'Only text files (.md or .txt) can be dropped here.',
        draftActions: {
          formatWithModel: 'Format with model',
          fillTemplate: 'Fill template',
          appendMissingSections: 'Append missing sections',
          viewTemplate: 'View template',
          copyTemplate: 'Copy template',
          copyFormattingPrompt: 'Copy formatting prompt',
          carryDraftIntoChat: 'Carry draft into chat',
          clipboardUnavailable: 'Clipboard unavailable. Select and copy the text manually.',
          templateAlreadyComplete: 'All template sections are present.',
        },
        format: {
          start: 'Start formatting',
          elapsedSeconds: (seconds) => `Formatting... ${seconds}s`,
          adopt: 'Adopt',
          downloadMd: 'Download .md',
          restoreOriginal: 'Restore original',
          confirmRestoreTitle: 'Restore original draft?',
          confirmRestoreBody: 'This will replace the edits you made after adopting the preview.',
          noReadyModel: 'No ready models available.',
          failed: 'Formatting failed. Try again.',
        },
      },
      nodeDetail: {
        title: 'Task details',
        summary: 'What happened',
        model: 'Model',
        elapsed: 'Time spent',
        cost: 'Cost',
        tests: 'Tests',
        changedFiles: 'Changed files',
        verdict: 'Reviewer verdict',
        close: 'Close',
        backToOverview: 'Back to run overview',
        loadFailed: 'Could not load the task details',
        statuses: {
          PENDING: 'PENDING',
          RUNNING: 'RUNNING',
          GATE_CHECKING: 'Gate checking',
          REVIEWING: 'REVIEWING',
          COOLDOWN: 'COOLDOWN',
          WAITING_HUMAN: 'Waiting human',
          PASSED: 'PASSED',
          FAILED: 'FAILED',
          SKIPPED: 'SKIPPED',
        },
        testStatuses: {
          passed: 'passed',
          failed: 'failed',
          not_run: 'not run',
          not_configured: 'not configured',
        },
        verdicts: {
          PASS: 'PASS',
          MINOR_FIX: 'Minor fix',
          MAJOR_REWORK: 'Major rework',
          PLAN_AMENDMENT: 'Plan amendment',
        },
      },
      decision: {
        title: 'Your decision is needed',
        submit: 'Submit decision',
        submitApprove: 'Approve',
        submitReject: 'Reject and pause the run',
        submitting: 'Submitting...',
        noteLabel: 'Note for the team (optional)',
        kindPlanAmendment: 'Scope conflict: task plan exceeds allowed files',
        kindMergeConflict: 'Merge conflict needs review',
        kindGeneral: 'Confirmation needed',
        gatePassed: 'Gate passed',
        gateFailed: 'Gate failed',
        progressLabel: 'Reviewer summary',
        blockerLabel: 'Where it is stuck',
        allowedPathsLabel: 'Files this task is allowed to edit',
        suggestedFixLabel: 'Reviewer suggestion',
        detailsToggle: (count: number) => `Issues the reviewer raised (${count})`,
        exemptLead: (version: number) => `Under the new approval policy (version ${version}), these no longer need your approval one by one:`,
        authExpired: {
          unknownTool: 'The provider',
          login: (tool, command) =>
            `${tool} login has expired: run \`${command}\` in a terminal, then continue`,
          apiKey: (tool, key) => `${tool} login has expired: check ${key}, then continue`,
          relogin: (tool) => `${tool} login has expired: sign in again, then continue`,
          stillNotReady: 'Still not signed in',
        },
        gateEnvironmentError: {
          notice: (command, reason) =>
            `The gate command ${command} could not start (${reason}). Fix the cause, then continue.`,
        },
        planSignoff: {
          title: 'Plan ready',
          hint: 'Before the first task starts, you can open a task or milestone on the canvas to change its models. "Pause for now" pauses the run; resuming it later starts the build without asking again.',
          approve: 'Confirm and start building',
          approveHint: 'Starts the first task with the current model settings.',
          reject: 'Pause for now',
          rejectHint: 'The run pauses. Resuming it starts the build without asking again.',
          effect: 'Start building with the current plan.',
          back: 'Back to plan confirmation',
        },
      },
      relay: {
        legendAria: 'What the lines mean',
        legendRecorded: 'Solid: an event records this handoff',
        legendPlanned: 'Dashed: drawn from the plan only, no event records a handoff',
        drawerAria: 'Details for what you selected',
        details: 'Technical details',
        unknown: 'Unknown',
        notRecorded: 'Not recorded',
        handoffsFailed: 'Could not load the handoff records. Lines without a loaded record stay dashed.',
        retry: 'Try again',
        failureRecovery: {
          retryWithModel: 'Retry with another model',
          confirmTitle: 'Confirm retry with another model',
          modelLabel: 'Model',
          effortLabel: 'Thinking effort',
          modelNoteLabel: 'Note for the model (optional)',
          scopeNote: 'Only this retry uses the selected model; later tasks keep their assigned models.',
          submitRetry: 'Retry with this model',
          cancel: 'Cancel',
          failedSuffix: ' (failed)',
          manualTakeover: 'Manual takeover',
          noWorktreeHint: 'No takeover worktree yet. Prepare one to edit and commit locally, then hand back to resume.',
          prepare: 'Prepare worktree',
          preparing: 'Preparing...',
          worktreePath: 'Worktree path',
          milestoneBranch: 'Milestone branch',
          copy: 'Copy',
          copied: 'Copied',
          status: {
            invalidBase: 'Current branch or base does not match the milestone branch. Switch back before handing back.',
            dirty: (count) => `${count} uncommitted ${count === 1 ? 'file' : 'files'} detected. Commit or discard changes before handing back.`,
            ahead: (count) => `${count} new ${count === 1 ? 'commit' : 'commits'} ready to hand back.`,
            awaitingCommit: 'Edit and commit in this worktree, then hand it back to resume from automated checks and milestone review.',
          },
          reviewNoteLabel: 'Note for milestone review (optional)',
          refresh: 'Refresh status',
          handBack: 'Hand back & continue',
          errors: {
            WORKTREE_DIRTY: 'The takeover worktree has uncommitted changes. Commit or discard them before continuing.',
            NO_HANDOFF_COMMIT: 'Commit your changes in the takeover worktree before handing it back.',
            INVALID_HANDOFF_BASE: 'Current branch or base does not match the milestone branch. Switch back before handing back.',
            RUN_NOT_FAILED: 'The run is no longer in a failed state. Refresh its status.',
            RUN_BUSY: 'The run is busy or waiting for a decision. Check its status before trying again.',
            HANDOFF_UNAVAILABLE: 'Manual takeover is unavailable for this run.',
            PROVIDER_NOT_READY: 'The selected model provider is not ready. Choose another model or check its connection in Workspace.',
            INVALID_INPUT: 'Check the input (notes are limited to 4,000 characters) and try again.',
          },
        },
        nodeModels: {
          taskTitle: 'Models for this task',
          milestoneTitle: 'Models for this milestone',
          taskHint: 'Changes apply when this task starts.',
          milestoneHint: 'Changes apply starting with the next review or fix.',
          executeModel: 'Execution model',
          taskReviewModel: 'Per-task review model',
          taskReviewNote: 'Used only if this task has its own review.',
          reviewModel: 'Review model',
          fixModel: 'Fix model',
          model: 'Model',
          effort: 'Thinking effort',
          useDefault: 'Use default',
          apply: 'Apply',
          reset: 'Reset to defaults',
          saveFailed: 'Could not save model settings.',
          errors: {
            NODE_NOT_EDITABLE: 'This task has started or this milestone has finished, so its models can no longer be changed.',
            RUN_STALE: 'This run has finished, so models can no longer be changed.',
            RUN_SUPERSEDED: 'This run was replaced by a newer one, so models can no longer be changed.',
            PROVIDER_NOT_READY: 'That tool is not ready. Check it in Workspace & tools, then try again.',
            unknown_provider: 'That tool is not set up for this project.',
            http_provider_cannot_edit: 'This model can only review, not execute tasks or fix. Choose another model.',
            invalid_model: 'This model or thinking effort is not available. Choose one from the list.',
            invalid_request: 'Could not apply this change. Refresh and try again.',
          },
        },
        decisionTitle: (taskId) => `Task ${taskId} needs a decision from you`,
        replyToTask: (taskId) => `Reply to task ${taskId}`,
        inRun: 'Run',
        viewingRun: 'Viewing run',
        backToCurrent: 'Back to the current run',
        backToBlueprint: 'Back to the blueprint',
        loadingRun: (shortId) => `Loading run ${shortId}...`,
        loadRunFailed: (shortId) => `Could not load run ${shortId}.`,
        runDecisionTitle: (shortId) => `Run ${shortId} needs a decision from you`,
        runDecisionMilestone: (milestoneId) => `The review of milestone ${milestoneId} asks for your call.`,
        runDecisionHint: 'Approve to let the run go on, or reject to pause it. A note for the team is optional.',
        approveRun: (shortId) => `Approve and let run ${shortId} continue`,
        rejectRun: (shortId) => `Reject and pause run ${shortId}`,
        overview: {
          title: 'Run overview',
          statuses: {
            PLANNING: 'The team is planning the work.',
            RUNNING: 'The team is working on the tasks.',
            WAITING_HUMAN: 'The team is waiting for your decision.',
            PAUSED: 'The run is paused.',
            FAILED: 'The run stopped because something failed.',
            READY_FOR_FINAL_GATE: 'The work is done and waits for your sign-off.',
            COMPLETED: 'The run is finished.',
            SUPERSEDED: 'A newer run replaced this one.',
          },
          statusOther: (status) => `The run reports the status ${status}.`,
          tasksDone: (done, total) => `${done} of ${total} tasks done`,
          holder: (names) => `Working now: ${names}`,
          noHolder: 'No step is working right now.',
          runId: 'Run ID',
          runStatus: 'Status code',
          pauseRun: (shortId) => `Pause run ${shortId}`,
          resumeRun: (shortId) => `Resume run ${shortId}`,
          stopRun: (shortId) => `Stop run ${shortId} and return to the blueprint`,
          exportCase: 'Export anonymized case',
          planLint: {
            title: 'Plan check',
            warnings: 'Warnings',
            info: 'Notes',
            undetermined: 'Undetermined',
            none: 'No issues found',
            noRecord: 'This run has no plan check record',
            relinted: 'Rechecked after the plan changed',
            failed: 'Plan check failed',
            expand: 'Show details',
            collapse: 'Hide details',
            checks: {
              verify_scope: 'Verify command outside the whitelist',
              criterion_unscheduled: 'Bound command not scheduled',
              criterion_unbound: 'Criterion not bound',
              parallel_overlap: 'Parallel task whitelists overlap',
              empty_scope: 'Empty whitelist',
            },
          },
        },
        panelTrace: {
          loading: 'Loading the consultation record...',
          loadFailed: 'The consultation record could not be loaded.',
          noRecord: 'No structured consultation record exists for this run.',
          noRecordForMember: 'The consultation record has no entry for this specialist.',
          failedTitle: 'This specialist failed. Recorded error:',
          noErrorRecorded: 'No error text was recorded.',
          unstructured: 'This report did not follow the required structure, so it could not be split into proposals. Full text:',
          reportUnavailable: 'The report file could not be read.',
          truncated: (bytes) => `Showing the first 200,000 bytes of ${bytes}.`,
          headings: {
            finding: 'Findings',
            recommendation: 'Recommendations',
            risk: 'Risks and open questions',
          },
          noneUnderHeading: 'None',
          citedPaths: 'Cited paths',
          notFound: 'not found',
          byline: 'Synthesizer:',
          adoptedIn: (topic) => `adopted in ${topic}`,
          turnedDownIn: (topic) => `turned down in ${topic}`,
          conflictIn: (topic) => `named as both adopted and turned down in ${topic}; recorded as invalid`,
          notReferenced: 'Not referenced by the synthesizer',
          reasonLabel: 'Reason:',
          noReason: 'No reason given.',
          fullReport: 'Full report',
          decisionsMissing: 'The synthesizer returned no decision list. The master spec is used as written.',
          decisionsMalformed: 'The synthesizer returned a decision list that could not be read. The master spec is used as written.',
          decisionsErrorLabel: 'Decision list error',
          decisionsHaveInvalid: 'Some decisions name proposals that do not exist. Those references are marked invalid.',
          noDisagreement: 'No disagreement was recorded.',
          disagreementsTitle: 'Disagreements',
          otherDecisionsTitle: 'Other decisions',
          decisionLabel: 'Decision:',
          ruleLabel: 'Rule applied:',
          rules: {
            code_truth_and_security: 'Verified code truth and security',
            simplicity: 'Simplicity',
            ux_refinement: 'UX refinement',
            project_rule: 'Project rule',
            unspecified: 'Not stated',
          },
          sideAdopted: 'Adopted (as stated by the synthesizer)',
          sideTurnedDown: 'Turned down (as stated by the synthesizer)',
          noneAdopted: 'No proposal adopted.',
          invalidRefsTitle: 'Invalid proposal references',
          invalidRole: {
            adopted: 'named as adopted; no such proposal',
            turned_down: 'named as turned down; no such proposal',
            conflict: 'named as both adopted and turned down',
          },
          openProposal: (id, perspective) => `Open proposal ${id} from ${perspective}`,
          masterSpecTitle: 'Master spec',
          masterSpecUnavailable: 'The master spec file could not be read.',
          countsLine: (proposals, decisions, disagreements) =>
            `${proposals} proposals, ${decisions} decisions, ${disagreements} disagreements`,
        },
        node: {
          states: {
            idle: 'Not started yet',
            active: 'Working now',
            passed: 'Done',
            retrying: 'Retrying or paused',
            escalated: 'Handed up for a stronger review',
            failed: 'Failed',
          },
          kinds: {
            router_node: 'This step sends each task to the worker for its tier.',
            gate_node: 'This step runs checks before work continues.',
            planner_node: 'This step turns the blueprint into tasks.',
            reviewer_node: 'This step reviews the finished tasks of one milestone before the work moves on.',
            human_gate_node: 'This is the last check before the result lands on your main branch.',
            worker_node: 'This expert gives an opinion before the plan is made.',
            merge_node: 'This step combines the expert opinions into one input for the plan.',
          },
          status: 'Status',
          role: 'Role',
          cost: 'Cost',
          portsTitle: 'Connections',
          ports: {
            in: 'Receives work from the previous step.', fix: 'Receives work sent back for changes.',
            dag: 'Sends the task map.', critical: 'Sends a critical task.', routine: 'Sends a routine task.',
            rfc: 'Sends the written plan.', out: 'Sends the result to the next step.',
            pass: 'Checks passed. Work can continue.', approve: 'The review accepted the work.',
            fail: 'A check failed. The work needs attention.', reject: 'The review declined the work.',
            minor_fix: 'Sends the work back for a small change.', escalate: 'Asks for a higher-level review.',
          },
          skippedInLean: 'Skipped in lean flow (no planner call)',
          notCalled: 'Not called',
          noModelCall: 'No model call',
        },
        handoff: {
          eyebrow: 'Handoff',
          recorded: (time) => `Handoff recorded - ${time}`,
          unknownStatus: 'Unknown: no event records this handoff',
          recordedSummary: (from, to) => `${from} handed the work on to ${to}.`,
          unknownSummary: 'This line follows the plan only. Each item below shows what was recorded, or says Unknown.',
          deliverables: 'Model calls',
          sides: { from: 'Handing over', to: 'Taking over' },
          callStatus: 'Result',
          viewPrompt: 'View prompt',
          viewOutput: 'View output',
          loading: 'Loading...',
          truncated: 'Only the first part is shown.',
          changedFiles: 'Changed files',
          noChangedFiles: 'No changed files',
          gates: 'Gate checks',
          noReceipts: 'No gate receipts',
          exitCode: (code) => `exit code ${code}`,
          couldNotRun: (reason) => `Could not run: ${reason}`,
          receiptPassed: 'Passed',
          receiptFailed: 'Failed',
          scopes: { task: 'Task check', milestone: 'Milestone gate', merge: 'Merge gate', final: 'Final approval' },
          outputTail: 'End of the output',
          review: 'Review verdict',
          reviewer: 'Reviewer',
          takeover: 'Current progress',
          takeoverStatus: 'Status',
          takeoverHolder: 'Handled by',
          blocked: 'Latest error',
          noBlocked: 'No error recorded',
        },
      },
      evidence: {
        title: 'Acceptance criteria and their evidence',
        plainGuide: 'Left: each acceptance criterion in the blueprint. Right: the evidence found. Green means every linked gate passed, red means one failed; gray rows were not verified automatically and need your own check.',
        plainLabel: 'In plain words:',
        note: 'A row is linked only when its own text names a gate command or a file word for word. Nothing is guessed.',
        summary: (passed, failed, total, environmentError) => `${passed} of ${total} criteria have a gate receipt that passed`
          + (failed > 0 ? `; ${failed} have a gate receipt that failed` : '')
          + (environmentError && environmentError > 0 ? `; ${environmentError} could not run because of the environment` : ''),
        criterion: 'Criterion',
        evidenceColumn: 'Evidence',
        states: {
          receipt_passed: 'Gate receipt: passed',
          receipt_failed: 'Gate receipt: failed',
          receipt_environment_error: 'Could not run',
          files_only: 'Changed files only',
          not_linked: 'Not linked',
          bound_not_run: 'Bound, not run',
        },
        passedNote: 'Automated checks ran and passed, confirming this requirement is met.',
        failedNote: 'Automated checks failed, so this requirement is not met yet. Open the details below or select this row to request changes.',
        environmentErrorNote: 'The automated check could not start because of the environment, so this requirement is neither passed nor failed. Open the details below and fix the environment, then run the check again.',
        filesOnlyNote: 'This run changed a file the criterion names. A changed file is not a check, so it does not count as passed.',
        notLinkedNote: 'This requirement does not name an automated check or changed file, so the system cannot verify it automatically. Please check it yourself.',
        boundNotRunNote: 'Automated check commands are linked to this requirement, but they have not run yet, so it is not counted as passed.',
        exitCodeOkHint: '(normal)',
        exitCodeFailHint: '(error)',
        plainTokens: {
          testCommand: 'automated tests',
          buildCommand: 'build or code check',
          apiCall: 'API request',
          file: 'file',
          command: 'automated check',
        },
        boundCommands: 'Bound commands:',
        proposalAwaiting: 'Model proposal, awaiting confirmation',
        confirmBinding: 'Confirm this binding',
        confirmFailed: 'Could not confirm this binding.',
        tickRow: (index) => `Select criterion ${index} for rework`,
        requestChangesForTicked: 'Request changes for the ticked criteria',
        changeNoteHeader: 'Criteria to address:',
        runLevelFiles: 'Run-level changed files',
        runLevelFilesNote: 'Files changed in this run that no acceptance criterion above named directly.',
        noRunLevelFiles: 'None.',
        openTask: (taskId) => `Task ${taskId}`,
        receipts: (count) => `Receipts (${count})`,
        files: 'Files:',
        runLevel: 'Run-level receipts',
        runLevelNote: 'These automated checks ran during this run, but no single requirement above named them directly. They are listed here for reference.',
        noRunLevel: 'None.',
        noCriteria: 'The blueprint of this run has no numbered acceptance criteria.',
        noRfc: 'The blueprint saved with this run could not be read, so there are no rows.',
        noReceiptsAtAll: 'This run recorded no gate receipts. Nothing here counts as passed.',
        loading: 'Loading the evidence...',
        failed: 'Could not load the evidence.',
        retry: 'Try again',
      },
      dock: {
        aria: 'Run activity',
        expand: 'Expand',
        collapse: 'Collapse',
        noEvents: 'No events yet',
        tabsAria: 'Run activity views',
        tabs: { timeline: 'Timeline', terminal: 'Model calls', gates: 'Gates', relay: 'Relay' },
        timelineLimit: (limit) => `Shows the latest ${limit} events only`,
        terminalNote: (limit) => `Calls from the latest ${limit} events only`,
        noCalls: 'No model calls among these events',
        output: 'Output',
        prompt: 'Prompt',
        viewMarkdown: 'Formatted',
        viewRaw: 'Raw',
        viewModeAria: 'Output display mode',
        gatesNote: 'Gate checks from this run',
        gatesFailed: 'Could not load the gate receipts.',
        relayNote: 'Model call timeline',
        relayFailed: 'Could not load the relay timeline.',
      },
      signOff: {
        title: 'Final Sign-Off',
        testsPassed: 'All tasks completed',
        testsSummary: (passed, total) => `${passed}/${total} tasks completed`,
        changedFiles: 'Changed files',
        battleReport: 'Open Battle Report',
        approve: 'Approve & merge',
        approveInto: (branch) => `Approve & merge into ${branch}`,
        revise: 'Request changes',
        reviseNote: 'Write what should change (required)',
        reviseHint: 'Submitting marks this run as superseded and returns to the blueprint with your note filled in; adjust the spec there, then launch again.',
        reviseSubmit: 'Send back to blueprint',
        rollback: 'Roll back',
        working: 'Processing...',
        rollbackHint: 'Available after approval while no newer commits land on your main branch.',
        rollbackConfirm: 'Roll back this merge? Your main branch returns to where it was before approval. Click Roll Back again to confirm, or press Esc to cancel.',
        done: 'Merged into your main branch. You can roll back while no newer commits land on it; the backup tag from run start stays as a recovery point.',
        revisedDone: 'Sent back with your notes. The run is paused until you resume it.',
        rolledBackDone: 'Rolled back. Your main branch is back where it was before approval.',
        kpiTests: 'Tasks completed',
        kpiFiles: 'Changed files',
        kpiCost: 'Total spend',
        kpiHumanInterventions: 'Human interventions',
        interventionDecision: 'decisions',
        interventionFailureAction: 'failure actions',
        interventionRunControl: 'run control',
        interventionOutcome: 'rework or rollbacks',
        interventionPolicy: 'policy changes',
        interventionScopeExtension: 'scope extensions',
        interventionRequiredSignoffs: (count) => `plus ${count} required ${count === 1 ? 'sign-off' : 'sign-offs'}`,
        interventionNone: 'fully unattended',
        interventionExcludesNote: 'Excludes files edited or Git commands run outside Studio',
        workspaceLocation: 'Project folder',
        openFolder: 'Open folder',
        openFile: 'Open',
        revealFile: 'Locate',
        openFailed: 'Could not open this path locally.',
        deliverablesTitle: 'What was built',
        deliverablesEmpty: 'No task deliverables reported yet.',
        battleReportInline: 'Battle Report',
        battleReportToggleShow: 'Expand report',
        battleReportToggleHide: 'Collapse report',
        battleReportLoading: 'Loading battle report...',
        battleReportFailed: 'Could not load inline battle report.',
        copyReport: 'Copy report',
        copiedReport: 'Copied',
        diff: {
          title: 'Code changes',
          fileCount: (count) => `${count} ${count === 1 ? 'file' : 'files'}`,
          lineCounts: (additions, deletions) =>
            `${additions} ${additions === 1 ? 'line' : 'lines'} added, ${deletions} ${deletions === 1 ? 'line' : 'lines'} removed`,
          noChanges: 'This run made no code changes.',
          unavailable: {
            legacy_run: 'This run was started by an older version, so its code changes cannot be shown here.',
            no_result: 'This run has no finished result yet, so there are no code changes to show.',
            commits_missing: 'Commits from this run are no longer in the repository, so code changes cannot be shown.',
          },
          loadError: 'Could not load code changes. You can still see the full list of changed files below.',
          viewLabel: 'View',
          viewPriority: 'By priority',
          viewTask: 'By task',
          milestoneHeading: (milestoneId, title) => `Milestone ${planItemEn(milestoneId, title)}`,
          taskHeading: (taskId, title) => `Task ${planItemEn(taskId, title)}`,
          milestoneFixes: 'Milestone fixes',
          otherChanges: 'Other changes',
          reasons: {
            reviewFlaggedTask: (taskId, title) => `Flagged in review: task ${planItemEn(taskId, title)}`,
            reviewFlaggedMilestone: (milestoneId, title) => `Flagged in review: milestone ${planItemEn(milestoneId, title)}`,
            reworkedTask: (taskId, title) => `Reworked: task ${planItemEn(taskId, title)}`,
            reworkedMilestone: (milestoneId, round, title) => `Reworked: milestone ${planItemEn(milestoneId, title)}, round ${round}`,
            coreTask: (taskId, title) => `Core task: ${planItemEn(taskId, title)}`,
            docs: 'Docs or generated',
            test: 'Tests',
            routine: 'Routine',
          },
          binary: 'Binary file. Its content is not shown.',
          noHunks: 'No text changes to show (for example, only file permissions changed).',
          deferred: 'This file has many changes, so its content is hidden by default.',
          loadFull: 'Load changes',
          loadingFull: 'Loading...',
          loadFailed: 'Could not load changes for this file.',
          retry: 'Try again',
          truncated: 'This file is too long. Only the first part is shown.',
          lineClipped: 'line too long, clipped',
          annotateLineNew: (line) => `Add a note on line ${line} (after the change)`,
          annotateLineOld: (line) => `Add a note on line ${line} (before the change)`,
          lineAnnotated: 'Has a note',
          rangeNew: (start, end) => `${start === end ? `Line ${start}` : `Lines ${start}-${end}`} (after the change)`,
          rangeOld: (start, end) => `${start === end ? `Line ${start}` : `Lines ${start}-${end}`} (before the change)`,
          noteLabel: 'Your note',
          save: 'Save note',
          cancel: 'Cancel',
          edit: 'Edit',
          remove: 'Delete',
          charCount: (count, limit) => `${count}/${limit} characters`,
          notesTitle: (count) => `Line notes (${count})`,
          notesHint: 'Click a line number to add a note. To select multiple lines, hold Shift and click another line number in the same column (before or after) within the same change block.',
          notesApproveHint: 'Notes are sent only with a change request. Approving does not include them.',
          noteOptional: 'Describe the overall change (optional when you have line notes)',
          notesIncluded: (count) => `Your ${count} line ${count === 1 ? 'note' : 'notes'} will be sent with this change request.`,
          storageUnavailable: 'Cannot save locally. Unsubmitted notes will be lost if you refresh or close this page.',
          limitCount: (limit) => `You have reached the ${limit}-note limit. Delete a note before adding another.`,
          limitText: (limit) => `A note can be at most ${limit} characters.`,
          limitCompiled: (limit) => `All notes together exceed ${limit} characters, so the change request cannot be sent. Shorten or delete some notes.`,
        },
      },
      errors: {
        dirtyWorkingTree: 'The working tree has uncommitted changes (dirty working tree). Commit or stash them, then try again.',
        notReadyForFinalGate: 'This run is not waiting for final sign-off anymore. Refresh to see its latest status.',
        rollbackRequiresCompleted: 'Rollback is available only right after a merge approval.',
        rollbackMovedPastMerge: 'Your main branch already has newer commits after this merge, so automatic rollback stopped safely.',
        emptyReviseNote: 'Please write a short note telling the team what to change.',
        requestTimedOut: 'The request got no answer in time.',
      },
      route: {
        unknownRun: (shortId) => `Run ${shortId} was not found in this workspace.`,
      },
      labLineup: {
        notice: 'Lineup from the Lab - this run only',
        waiting: 'A Lab lineup is ready and will apply to your next blueprint.',
        discard: 'Discard Lab lineup',
        kept: (roles) => `Kept current selection for unavailable roles: ${roles}.`,
      },
      timeMachine: {
        title: 'Revision history (pick one to roll back)',
        afterRollback: 'After the rollback this run will be paused.',
        railAria: 'Run lineage targets',
        kinds: {
          original_base: 'Original base before all revisions',
          previous_revision: 'Previous revision result',
          pre_merge: 'Base branch before merge',
          middle: 'Earlier ancestor revision',
          current: 'Current revision',
          child: 'Newer child revision',
        },
        reasons: {
          middle: 'Only the immediate parent revision or the original base can be restored directly.',
          current: 'This is the revision currently shown.',
          newer: 'This is a newer child revision.',
          merged: 'Already merged; only undoing the merge on the base branch is available.',
          not_settled: 'Wait until this run settles at Sign-Off or Paused before rolling back.',
          base_moved: 'The base branch has new commits past this merge; automatic undo is disabled.',
          read_only: 'This run is read-only and cannot be rolled back here.',
          sha_missing: 'Commit SHA was not recorded for this target.',
        },
        previewTitle: 'Rollback preview',
        branch: 'Branch to move',
        fromSha: 'Current commit',
        toSha: 'Restore to commit',
        dropped: 'Dropped',
        kept: 'Kept',
        droppedMergeOnly: 'Merge commit on the base branch only',
        keptBranchAndResult: 'Run branch and its result commit',
        keptParentChain: 'Parent revision result and earlier commits',
        keptBaseCommit: 'Original base commit',
        rfcTitle: 'Blueprint comparison',
        currentRfc: 'Current revision blueprint',
        targetRfc: 'Target revision blueprint',
        rfcLoading: 'Loading saved blueprint snapshots...',
        rfcIdentical: 'Both revisions saved the same blueprint text.',
        rfcMissing: 'No saved blueprint snapshot was found for this run.',
        rfcNoneForBase: 'The original base predates this run chain and has no blueprint snapshot.',
        rfcSameRevision: 'Undoing the merge keeps the same revision blueprint.',
        rfcError: 'Could not load the blueprint snapshot.',
        rfcTruncated: 'Snapshot truncated to the maximum preview size.',
        onlyInCurrent: 'Lines only in current revision',
        onlyInTarget: 'Lines only in target revision',
      },
      inbox: {
        label: 'Inbox',
        buttonAria: (count) => (count > 0 ? `Decision inbox (${count} open)` : 'Decision inbox (empty)'),
        empty: 'No runs currently need your input.',
        windowNote: (window) => `Covers only the latest ${window} runs`,
        kinds: {
          waiting_human: 'Human decision',
          ready_for_final_gate: 'Ready for sign-off',
          failed: 'Run failed',
          paused: 'Run paused',
          long_cooldown: 'Quota cooldown',
        },
        targetTask: (taskId) => `Task ${taskId}`,
        targetMilestone: (milestoneId) => `Milestone ${milestoneId}`,
        targetSignOff: 'Final sign-off',
        targetRun: 'Whole run',
        archive: 'Archive',
        unarchive: 'Unarchive',
        archived: 'Archived',
        archivedToast: 'Archived',
        unarchivedToast: 'Unarchived',
        archiveAria: (runId) => `Archive run ${runId}`,
      },
      briefing: {
        title: 'Since you left',
        markAria: 'New activity since you left',
        entryLabel: 'View since you left',
        loading: 'Loading activity...',
        noCursor: 'No time away is recorded yet. Switch away from or close Studio and come back, and this lists what happened meanwhile.',
        empty: 'No new events since then.',
        since: (when) => `Since ${when}`,
        runSince: (when) => `This run was read up to ${when}; only later events are listed`,
        markAll: 'Mark all as read',
        markRun: 'Mark as read',
        openBuild: 'Open in Build',
        openSignOff: 'Open in Sign-Off',
        eventCount: (count) => `${count} ${count === 1 ? 'event' : 'events'}`,
        range: (first, last) => `${first} to ${last}`,
        humanInterventions: (count) => `Human interventions ${count}`,
        counts: {
          run_completed: 'Run completed',
          run_failed: 'Run failed',
          run_paused: 'Run paused',
          run_resumed: 'Run resumed',
          milestones_passed: 'Milestones passed',
          milestones_rejected: 'Milestones rejected',
          tasks_passed: 'Tasks passed',
          tasks_failed: 'Tasks failed',
          tasks_escalated: 'Tasks escalated',
          gate_passed: 'Gate receipts passed',
          gate_failed: 'Gate receipts failed',
          decisions_resolved: 'Human decisions resolved',
          diagnoses: 'Failure diagnoses',
          failure_actions: 'Retries you started after a failure',
          failure_actions_auto: 'Retries the engine applied under the project setting',
          diagnosis_activity: 'Other diagnosis records',
          plan_lint_warnings: 'Plan check warnings',
          other: 'Other events',
        },
        notableTitle: 'Notable events',
        notableNone: 'No notable events',
        notableMore: (shown, total) => `Showing ${shown} of ${total} notable events`,
        exitCode: (code) => `Exit code ${code}`,
        couldNotRun: (reason) => `Could not run: ${reason}`,
        waitingTitle: 'Waiting now',
      },
      swimlanes: {
        aria: 'Model relay swimlanes',
        unknownModel: 'Unknown model',
        openEnded: 'End not recorded',
        duration: (sec) => `Duration: ${sec}`,
        callsSummary: (calls, models) => `${calls} call(s) across ${models} model lane(s)`,
      },
      liveOutput: {
        title: 'Live output',
        regionAria: 'Live output of the model call',
        raw: 'Raw output',
        backToLatest: 'Back to latest',
        noCall: 'No model call has started here yet.',
        unavailable: 'This call has no live output.',
        waiting: 'The call is running but has printed nothing yet. Some tools only print when they finish.',
        receiving: 'Receiving events. Waiting for text or a tool call.',
        ended: 'This call has ended.',
        capped: 'The output is too long. The rest was not recorded.',
        earlierOmitted: 'Earlier output is not shown.',
      },
      blockedScope: (inMilestone, laterMilestones, laterTasks) => {
        const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? '' : 's'}`;
        const later = laterMilestones > 0
          ? `${count(laterMilestones, 'later milestone')}${laterTasks > 0 ? ` with ${count(laterTasks, 'task')}` : ''}`
          : laterTasks > 0 ? count(laterTasks, 'later task') : '';
        const here = inMilestone > 0 ? `${count(inMilestone, 'task')} in this milestone` : '';
        return `Holds up ${[here, later].filter(Boolean).join(', plus ')}.`;
      },
      quota: {
        sectionTitle: 'Provider Quotas',
        pillReset: (provider, clock) => `${provider}: resets ${clock}`,
        pillCooldown: (provider, remaining) => `${provider}: cooldown ${remaining}`,
        pillBilling: (provider) => `${provider}: credit exhausted`,
        drawerWaitingReset: (provider, remaining, clock) =>
          `${provider} waiting for quota reset in ${remaining} (at ${clock}); auto-resumes then, or switch model above.`,
        drawerCooldown: (provider, remaining) => `${provider} rate-limited; retrying in ${remaining}.`,
        drawerBilling: (provider) => `${provider} credit or monthly cap exhausted; top up or switch provider.`,
      },
      remoteAccess: {
        groupTitle: 'Remote & Mobile Access',
        groupNote: 'Pair your phone over Tailscale, an HTTPS tunnel, or approved LAN access.',
        enableLabel: 'Enable remote authentication',
        enableDesc: 'Remote devices must pair with a one-time code. This browser stays signed in.',
        enableHintDesktop: 'Once enabled, reopen Studio in other browsers on this computer using the VibeBaton Studio launcher.',
        loopbackBindNote: (port) =>
          `Studio is currently bound to 127.0.0.1:${port}. Use a local tunnel (e.g. Cloudflare Tunnel) or restart with baton ui --host 0.0.0.0 --port ${port} for Tailscale/LAN.`,
        plaintextLanLabel: 'Allow plaintext LAN HTTP',
        plaintextLanWarning: 'Unencrypted HTTP on local Wi-Fi can expose pairing codes and cookies to sniffers. Tailscale or HTTPS tunnels are recommended.',
        remoteFinalizeLabel: 'Allow approving final merge from mobile',
        remoteFinalizeWarning: 'Disabled by default so mobile only approves run decisions, retries, or revision requests.',
        urlLabel: 'Address encoded in QR link',
        urlPlaceholder: 'https://studio.example.com',
        generateQr: 'Generate Phone Pairing QR',
        generatingQr: 'Generating QR...',
        qrTitle: 'Scan with Phone Camera',
        qrExpires: (remaining) => `One-time code expires in ${remaining}`,
        qrExpired: 'Pairing code expired; generate a new QR code.',
        manualCodeLabel: 'One-time code',
        copyLink: 'Copy pairing link',
        copiedLink: 'Copied',
        devicesTitle: (count) => `Paired devices (${count})`,
        noDevices: 'No paired mobile sessions.',
        desktopSessionTag: 'This computer',
        currentSessionTag: 'Current',
        revokeAll: 'Revoke all devices',
        revokeAllHint: 'Only phones will be signed out. Desktop sessions stay active.',
        revokeOne: 'Revoke',
        cannotRevokeCurrent: 'This is the session this window is using, so it cannot be removed here.',
        desktopOnlyNote: 'Remote access settings can only be changed on desktop localhost.',
        loginTitle: 'Pair This Device',
        loginSubtitle: 'Enter the 12-character one-time code from VibeBaton Desktop Settings -> Data.',
        desktopUseHereTitle: 'Use on this computer',
        desktopUseHereBody: 'Reopen Studio from the VibeBaton Studio launcher or run baton open in a terminal.',
        desktopCodeExpired: 'This code has expired. Please reopen Studio.',
        plaintextBlocked: 'Plaintext LAN HTTP is disabled. Connect via Tailscale / HTTPS tunnel, or enable plaintext LAN in Desktop Settings.',
        codeLabel: 'Pairing code',
        codePlaceholder: 'XXXX-XXXX-XXXX',
        loginButton: 'Unlock Studio',
        pairingInProgress: 'Verifying pairing code...',
        invalidCode: 'Pairing code is invalid or expired. Generate a fresh code on desktop.',
        rateLimited: (seconds) => `Too many failed attempts. Wait ${seconds}s before trying again.`,
        mobileStatusTitle: 'Run Status',
        mobileInboxTitle: 'Action Required',
        mobileProgressTitle: 'Live Progress',
        mobileSignOffTitle: 'Final Sign-Off',
        mobileOutputHeading: 'Latest Model Output',
        mobileEventsHeading: 'Timeline Events',
        mobileNoOutput: 'No active call output yet.',
        mobileDiffHeading: (count) => `Changed files (${count}, sorted by risk)`,
        mobileShowDiff: 'Show diff',
        mobileHideDiff: 'Hide diff',
        mobileDiffUnavailable: 'Code diff is unavailable for this run.',
        mobileRemoteFinalizeDisabled: 'Final merge approval from mobile is disabled in Desktop Settings. Review here or switch to Desktop to merge.',
        mobileSignOut: 'Lock',
        mobileDecisionNote: 'Optional note for the team',
        mobileRetryNote: 'Hint for retry',
        mobileModelLabel: 'Retry model',
        mobileRetryButton: 'Retry run',
        mobileApproveMerge: 'Approve & merge in background',
        mobileReviseButton: 'Request changes',
        mobileRevisePlaceholder: 'Describe what needs to change before merging...',
        mobileNoActiveRun: 'No run selected yet. Start one on desktop or pick a recent run above.',
        mobileDesktopSettings: 'Settings',
      },
    },
    lab: {
      banner: 'Lab: design and rehearse workflows here. Nothing actually runs or touches your project files.',
      launchWithLineup: 'Use this lineup in Blueprint',
    },
    projectDefaults: {
      title: 'Project defaults',
      scope: 'Project default',
      description: 'Changes here write to .baton/baton.toml for future runs in this repository.',
      budget: 'Budget profile',
      rolesTitle: 'Role defaults',
      provider: 'Provider',
      channel: 'Channel',
      model: 'Model',
      effort: 'Effort',
      customModelOption: 'Custom model...',
      customModelInput: 'Custom model ID',
      effortDefault: 'Model default',
      rolesNote: 'Each role uses these models by default. A model the planner names for a task comes first; Eco and Max quality may switch a single task to a cheaper or stronger model; with only one tool available, effort follows the budget profile.',
      policyHelp: 'Which checkpoints pause a run until you approve.',
      customModelTag: 'Custom',
      save: 'Save role',
      saving: 'Saving...',
      loadFailed: 'Could not load project defaults.',
      worktreePresets: {
        title: 'Task worktree presets',
        note: 'Writes [worktree] in .baton/baton.toml so every task worktree reuses shared dependencies and receives test configs.',
        sharedDirsLabel: 'Shared dependency directories',
        sharedDirsHelp: 'One relative path per line (e.g. .venv, web/node_modules). Linked into each task worktree without copying.',
        copyFilesLabel: 'Copied test configuration files',
        copyFilesHelp: 'One relative path per line (e.g. .env.test). Unmodified copies stay hidden from git diffs and task commits.',
        copyFilesSecurityNote: 'Task models can read files copied into the worktree. Only include local test configs here, never production secrets.',
        candidatesLabel: 'Detected in workspace:',
        applyRecommended: 'Apply recommended presets',
        applySuccess: 'Recommended worktree presets saved.',
        editableVenvWarning: (dirs) => `Editable install detected in ${dirs} pointing to the main workspace; VibeBaton puts each task worktree src/ and root first on PYTHONPATH so gates import worktree code.`,
        missingPathsWarning: (paths) => `Not found in workspace: ${paths}`,
        legacyFallbackNote: 'Using default web/node_modules sharing until [worktree] is saved explicitly.',
        save: 'Save worktree presets',
        saving: 'Saving...',
        saved: 'Worktree presets saved.',
        loadFailed: 'Could not load worktree presets.',
      },
    },
    glossary: {
      open: 'Glossary',
      title: 'Glossary',
      all: 'All',
      close: 'Close',
      search: 'Search terms...',
      plain: 'In plain words',
      pro: 'Technical detail',
      related: 'Related terms',
      gotIt: 'Got it, stop marking',
      empty: 'No matching terms.',
    },
  },
  zh: {
    approvalPolicy: APPROVAL_POLICY_ZH,
    settings: SETTINGS_ZH,
    palette: PALETTE_ZH,
    landing: {
      unavailable: '无法打开目标位置：{reason}，已停留在{parent}',
      pendingSelection: '请先处理待决事项，处理后会显示所选任务',
      needs_local: '需要连接本机 Studio',
      not_in_lab: '工作流实验室内不可用',
      stage_mismatch: '运行阶段已变化',
      no_decision: '当前没有待处理的决策',
      section_missing: '找不到对应的区块',
      item_missing: '找不到指定的条目',
      timeout: '加载超时',
      invalid_params: '参数无效',
      only_latest_failure: '仅可查看最近一次失败',
    },
    docTitle: 'VibeBaton — 多智能体工作流画布',
    header: {
      localConnected: '本地模式',
      standaloneDemo: '独立演示模式',
      languageAria: '界面语言',
      guideButton: '教程',
      switchToLight: '切换到浅色模式',
      switchToDark: '切换到深色模式',
      soundButtonAria: '液体切换音效设置',
      soundTitle: '界面音效',
      soundToggleLabel: '开启音效',
      soundVolumeLabel: '音量',
      soundPreview: '试听',
      soundOn: '已开启',
      soundOff: '默认关闭',
      modeReplay: '案例回放',
      lab: '工作流实验室',
      backToWorkbench: '返回工作台',
      projectDefaults: '项目默认配置',
    },
    tabs: {
      ariaLabel: '工作区视图',
      canvas: '画布',
      sidebar: '侧边栏',
      inspector: '属性检查',
    },
    splitPane: {
      sidebarHandleLabel: '调整侧边栏宽度',
      inspectorHandleLabel: '调整属性检查面板宽度',
      resizeHint: '双击恢复面板默认宽度。',
    },
    sidebar: {
      presetsTitle: '预置工作流',
      nodePaletteTitle: '节点面板',
      importExportTitle: '导入与导出',
      importButton: '导入 .baton.json',
      exportButton: '导出 JSON',
      shareButton: '分享链接',
      validationTitle: '图校验',
      notValidated: '未校验',
      valid: '校验通过',
      validWithWarnings: (count) => `通过 · ${count} 条警告`,
      invalidWithErrors: (count) => `无效 · ${count} 条错误`,
      presetCounts: (nodes, edges) => `${nodes} 节点 · ${edges} 连线`,
      difficulty: {
        beginner: '入门',
        intermediate: '进阶',
        pro: '专业',
        expert: '专家',
        live: '实时',
      },
      roleMustBeString: (index) => `第 ${index} 个节点的角色字段必须为字符串`,
      liveRunTitle: '实时运行工作流',
      liveRunHint: '点击查看真实里程碑与任务 DAG',
      liveRunTasks: (passed, total) => `${passed}/${total} 个任务`,
      liveRunActiveBadge: '实时同步',
    },
    transfer: {
      sectionTitle: '工作流配方与案例分享',
      sectionSubtitle: '配方（.baton.json）用于保存或分享工作流结构，案例（.baton-case.json）用于导出并在画布回放运行记录。',
      recipeBadge: '配方',
      caseBadge: '运行案例',
      importCard: {
        title: '导入配方或案例',
        desc: '选择文件、粘贴 JSON 或配方链接。',
      },
      exportRecipeCard: {
        title: '导出配方',
        desc: '保存或分享当前工作流。',
      },
      exportCaseCard: {
        title: '导出运行案例',
        desc: '生成已脱敏的运行回放。',
      },
      importModal: {
        title: '导入配方或案例',
        dropHint: '将 .baton.json 或 .baton-case.json 文件拖到此处，或点击选择文件。',
        pasteLabel: '粘贴 JSON 或配方链接',
        detectRecipe: '已识别配方',
        detectCase: '已识别运行案例',
        invalid: '请输入有效的配方、案例或配方链接。',
        nodes: '节点',
        edges: '连线',
        duration: '耗时',
        tasks: '任务',
        validationOk: '校验通过',
        validationFail: '校验失败',
        redactionClean: '脱敏检查通过',
        redactionWarn: '请检查脱敏结果',
        applyRecipe: '将配方应用到画布',
        loadCase: '加载并回放案例',
        overwriteWarning: '继续操作将替换当前画布。',
        errors: {
          sizeLimit: '导入内容超过 4 MB 大小上限。',
          notTransfer: '请输入配方、回放案例或配方分享链接。',
          caseSchema: '案例文件的 schema_version 必须为 baton-case/v1。',
          caseFields: '案例文件缺少 case_id、title、summary 或 created_at 文本字段。',
          caseTutorialFlag: 'isOfficialTutorial 必须为布尔值。',
          caseMeta: '案例 meta 缺少运行指标、模型、阶段或计费信息。',
          caseRedaction: '案例 redaction_report 缺少各项脱敏计数或 clean 标记。',
          caseTraceEmpty: '案例轨迹至少需包含一个事件。',
          caseTraceEvent: '每个轨迹事件都需要数值型 seq 和 timestamp、kind 以及回放字段。',
          unreachableNode: (id) => `节点“${id}”无法从任何入口到达`,
          graph: {
            notObject: (path) => `${path} 必须是 JSON 对象`,
            missingField: (path, name) => `${path} 缺少必填字段“${name}”`,
            wrongType: (path, name, type) => `${path}.${name} 的类型必须是 ${type}`,
            unknownNodeType: (type, path) => `${path}.type 的节点类型“${type}”无法识别`,
            badPosition: (path) => `${path}.position 的 x 和 y 必须是有限的数字`,
            handlesNotStrings: (path) => `${path} 的端口名必须是字符串`,
            maxLoopsNotInteger: (path) => `${path}.max_loops 必须是整数`,
            noNodes: '工作流至少需包含一个节点',
            duplicateNode: (id) => `节点 ID“${id}”重复`,
            duplicateEdge: (id) => `连线 ID“${id}”重复`,
            danglingSource: (edge, node) => `连线“${edge}”的起点“${node}”不存在`,
            danglingTarget: (edge, node) => `连线“${edge}”的终点“${node}”不存在`,
            noEntry: '工作流没有入口节点',
            unboundedCycle: (path) => `循环未设置有效的 max_loops（须 ≥ 1）：${path}`,
          },
        },
      },
      exportRecipeModal: {
        title: '导出配方',
        assurance: '包含流程结构与画布节点配置（含模型与门禁命令），不含运行记录与项目文件。分享前建议在 JSON 预览中核对。',
        download: '下载 .baton.json',
        copyJson: '复制 JSON',
        copyLink: '复制配方链接',
        copied: '已复制到剪贴板',
        previewToggle: '预览 JSON',
        counts: (nodes, edges) => `${nodes} 个节点 · ${edges} 条连线`,
        manualCopyHint: '请手动复制下方内容。',
      },
      exportCaseModal: {
        title: '导出运行案例',
        titleLabel: '案例标题',
        includeReviews: '包含已脱敏的审校摘要',
        anonymize: '匿名化运行 ID',
        checklistTitle: '脱敏检查清单',
        secrets: '已遮蔽密钥',
        paths: '已匿名化路径',
        emails: '已遮蔽邮箱地址',
        ips: '已遮蔽内网 IP 地址',
        diffs: '已移除原始代码差异',
        stacks: '已移除堆栈追踪',
        verifiedClean: '脱敏检查通过',
        notClean: '分享前请检查脱敏结果',
        download: '下载 .baton-case.json',
        copyJson: '复制案例 JSON',
        copied: '已复制',
        defaultTitle: '运行回放',
        previewReplay: '在播放器中预览',
        loading: '正在生成运行案例…',
        error: '生成运行案例失败。',
      },
      playback: {
        startPrefix: '开始回放：',
        switcherLabel: '选择回放案例',
        importAnother: '导入其他案例',
        summaryPill: (elapsed, passed, total, { separator = ' · ', clean = true } = {}) =>
          [elapsed, `${passed}/${total} 项任务`, clean ? '脱敏回放' : '请检查脱敏结果'].join(separator),
      },
    },
    nodeTypes: {
      planner_node: '规划',
      router_node: '路由',
      worker_node: '执行',
      gate_node: '门禁',
      reviewer_node: '审校',
      merge_node: '合入',
      human_gate_node: '人工终审',
    },
    nodeStates: {
      active: '● 运行中',
      retrying: '↻ 重试中',
      escalated: '▲ 已升级',
      passed: '✓ 通过',
      failed: '✕ 失败',
    },
    nodeCard: {
      parallelWorkersTitle: '并发执行数',
      microReview: '微审',
      manual: '自选模型',
    },
    liveClock: {
      live: '实时计时',
      liveBadgeLabel: '计时进行中',
    },
    attention: {
      humanAttentionRequired: '需要人工处理',
      waitingHuman: '等待人工裁决',
      readyForFinalGate: '待终审合入',
      failed: '运行失败',
      paused: '运行已暂停',
      longCooldown: '供应方配额冷却中',
      approve: '批准',
      reject: '拒绝',
      resume: '恢复运行',
      viewBattleReport: '查看战报',
      enableDesktopAlerts: '启用桌面提醒',
      notificationsEnabled: '桌面提醒已启用',
      notificationsBlocked: '桌面提醒已被阻止',
      dismiss: '关闭提醒',
      rejectNotePlaceholder: '填写拒绝理由',
      fallbackDetails: {
        waiting_human: '运行正在等待人工裁决。',
        ready_for_final_gate: '全部里程碑已通过，等待终审。',
        failed: '运行因错误而停止。',
        paused: '运行当前处于暂停状态。',
        long_cooldown: '任务正在等待供应方配额恢复。',
      },
      docTitlePrefix: '[⚠ 提醒 ',
      badges: {
        waiting_human: '人工裁决',
        ready_for_final_gate: '终审',
        failed: '失败',
        paused: '暂停',
        long_cooldown: '配额冷却',
      },
    },
    playback: {
      scenarioAria: '仿真场景',
      scenarios: {
        happy_path: '正常流转',
        gate_retry: '门禁重试',
        escalate: '熔断升级',
      },
      scenarioModeBadge: '演练剧本（只读演示）',
      scenarioDescriptions: {
        happy_path: '模拟编写与测试一次通过、直达人工验收的流程（只读演示，不消耗额度）。',
        gate_retry: '模拟首次测试失败后，自动打回修复并重测的闭环流程。',
        escalate: '模拟常规模型受阻时，自动升级交由更强模型接手的流程。',
      },
      scenarioUnsupported: {
        gate_retry: (presetName) => `当前「${presetName}」预设未配置测试失败重试路径，推演流程与「正常流转」相同。`,
        escalate: (presetName) => `当前「${presetName}」预设未配置审校升级路径，推演流程与「正常流转」相同。`,
      },
      switchScenarioPreset: (presetName, scriptLabel) => `切换至「${presetName}」查看${scriptLabel}演示`,
      replayButton: '一期实录回放（60×）',
      replayTitle: 'VibeBaton 首期自举开发实录：107 分钟 60 倍速回放',
      exitReplay: '退出回放',
      play: '播放',
      pause: '暂停',
      stepBack: '单步后退',
      stepForward: '单步前进',
      reset: '重置回放',
      speedAria: (speed) => `回放倍速 ${speed}x`,
      stepCount: (step, total) => `步骤 ${step} / ${total}`,
      ready: '就绪',
      waitValidation: '工作流校验通过后才能推演',
      traceKinds: {
        node_started: '节点启动',
        node_completed: '节点完成',
        node_failed: '节点失败',
        edge_traversed: '连线流转',
        loop_limit_reached: '达到循环上限',
        graph_completed: '流程完成',
        graph_halted: '流程中止',
      },
    },
    inspector: {
      asideAria: '工作流属性面板',
      tablistAria: '属性检查视图',
      tabInspector: '属性检查',
      tabTrace: '推演与回放轨迹',
      detailsId: '编号',
      detailsName: '名称',
      detailsDifficulty: '难度',
      detailsDescription: '说明',
      detailsNodes: '节点数',
      detailsEdges: '连线数',
      emptyHint: '点击画布上的节点或连线，可修改名称、角色、模型和循环次数。',
      nodeHeadingPrefix: '节点',
      edgeHeadingPrefix: '连线',
      fields: {
        label: '名称',
        role: '角色',
        provider: '供应方',
        model: '模型',
        maxLoops: '最大循环',
        sourceHandle: '流转条件（源端口）',
        sourceHandlePlaceholder: '如 pass、fail、critical',
        targetHandle: '目标端口',
        targetHandlePlaceholder: '通常为 in',
      },
      saveHotReload: '保存到 baton.toml（热重载）',
      canvasImmediateNote: '此处修改仅影响实验室配方。如需修改项目默认模型，请前往「设置 → 项目配置」。',
      demoHotSwapHintPrefix: '本地运行 ',
      demoHotSwapHintSuffix: ' 即可实时热切换模型',
      traceTitle: '执行轨迹',
      traceAria: '仿真轨迹',
      noTrace: '暂无轨迹数据。',
      liveSectionAria: '实时运行',
      liveTitle: '实时运行',
      reconnecting: '重连中…',
      runSyncing: '正在加载选中运行…',
      runSyncFailed: '选中运行加载失败，请刷新或切换其他运行。',
      runHistoryLabel: '历史运行切换',
      runHistoryOption: (id, status, passed, total, elapsed) => `${id} · ${status}（${passed}/${total} 任务 · ${elapsed}）`,
      stageTimingTitle: '阶段耗时明细',
      modelRuntimeTitle: '模型运行统计',
      billingTitle: 'Token 用量与费用',
      billingTotalCost: (usd) => `总费用 ${usd}`,
      billingTokens: (prompt, completion, cached) => `输入 ${prompt} · 输出 ${completion} · 缓存 ${cached}`,
      billingPerModel: (prompt, completion) => `输入 ${prompt} · 输出 ${completion}`,
      billingExactBadge: '精确计费',
      billingNotReported: '未上报',
      billingCoverage: (reported, total) => `${total} 次调用中 ${reported} 次上报了用量`,
      totalElapsed: (elapsed) => `总耗时：${elapsed}`,
      estimatedTag: '推算',
      callCount: (count) => `${count} 次调用`,
      avgDuration: (avg) => `均耗 ${avg}`,
      taskDetailHint: '点击任意任务行可展开门禁、白名单与审校事件详情',
      taskDetailTitle: '任务审计详情',
      taskDetailModel: '分配模型',
      taskDetailDuration: '耗时',
      taskDetailCounters: (heal, reject, escalated) => `自愈重试 ${heal} 次 · 审校退回 ${reject} 次 · 升级接管 ${escalated} 次`,
      taskDetailFiles: '允许改动的文件',
      taskDetailLastError: '最近一次错误',
      taskDetailEvents: '任务事件',
      taskDetailNoEvents: '当前任务暂无事件记录。',
      startRealRun: '前往引导模式启动运行',
      battleReport: '战报',
      pauseRun: '暂停',
      resumeRun: '恢复',
      decisionNote: '审批备注（可选）',
      approve: '批准',
      reject: '驳回',
      tasksAria: '任务列表',
      table: {
        id: '编号',
        title: '标题',
        tier: '层级',
        status: '状态',
        assignee: '执行角色',
      },
      noTasks: '暂无任务。',
      noRuns: '暂无运行记录。',
      runStatuses: {
        PLANNING: '规划中',
        IN_PROGRESS: '进行中',
        REVIEWING: '审校中',
        GATE_CHECKING: '门禁检查中',
        COOLDOWN: '配额冷却中',
        RUNNING: '运行中',
        PAUSED: '已暂停',
        WAITING_HUMAN: '等待人工审批',
        READY_FOR_FINAL_GATE: '待终审合入',
        COMPLETED: '已完成',
        FAILED: '已失败',
        HALTED: '已中止',
        SUPERSEDED: '已被接替',
        SKIPPED: '已跳过',
        IDLE: '空闲',
        PASSED: '已通过',
        PENDING: '排队中',
        REJECTED: '已驳回',
        CANCELLED: '已取消',
        ESCALATED: '已升级',
        UNKNOWN: '未知状态',
      },
      eventLogTitle: '事件日志',
      eventLogAria: '运行事件日志',
      mergeConflictEventKinds: {
        merge_conflict_detected: '检测到合并冲突',
        merge_conflict_resolved: '合并冲突已解决',
        merge_conflict_failed: '合并冲突解决失败',
      },
      noEvents: '暂无事件。',
      originalNote: '查看原文',
      planningStageLabel: '01_PLAN · 规划',
      panelStageLabel: '专家会诊',
      liveGraphNodes: {
        specialist: '会诊专家',
        synthesizer: '综合裁决',
      },
      modalReportTitle: '战报详情',
      reportRendered: '渲染视图',
      reportRaw: '原始 Markdown',
      reportCopy: '复制 Markdown',
      copiedInline: '已复制',
      rfcSourceLegend: 'RFC 来源',
      rfcMarkdownOption: 'RFC Markdown 文本',
      rfcRepoPathOption: '仓库路径',
      rfcMarkdownAria: 'RFC Markdown 内容',
      rfcRepoPathAria: '仓库相对路径',
      runModeLabel: '运行模式',
      runModes: {
        overnight: '通宵无人值守',
        interactive: '交互式',
      },
      cancel: '取消',
      startRun: '立即启动',
      errors: {
        enterRelativePath: '请输入相对于仓库根目录的路径。',
      },
      modalCloseAria: '关闭弹窗',
    },
    toasts: {
      imported: (name) => `已导入工作流：${name}`,
      loadedShared: (name) => `已加载分享工作流：${name}`,
      invalidShared: (reason) => `无效的分享链接：${reason}`,
      shareCopied: '已复制分享链接到剪贴板',
      shareUpdatedBar: '已将分享链接更新至地址栏',
      replayLoaded: '已加载一期真实自举回放（v0.2.0 · 107 分钟 @ 60×）',
      unknownPreset: (id) => `未知预置工作流 '${id}'`,
      savedRole: (role, model) => `已保存 ${role} → ${model}（热重载生效）`,
      reportCopied: '已复制战报 Markdown 到剪贴板',
    },
    quickStart: {
      title: '快速开始与新手教程',
      subtitle: '通过蓝图规划、自动施工、验收合入完成开发。实验室仅用于模拟推演（不改动项目），真实运行请点击顶栏「返回工作台」。',
      tablistAria: '教程分页',
      tabQuickStart: '快速开始',
      tabLegend: '图例与快捷键',
      tabTutorial: '详细教程',
      steps: {
        tryStarterTitle: '播放「极简入门双层流」模拟',
        tryStarterDesc: '将画布切换为 OpenCode Go 极简双层工作流，播放完整接力演示。',
        watchReplayTitle: '观看一次真实开发回放（60× 快放）',
        watchReplayDesc: 'VibeBaton 自举开发的真实记录：含 3 个里程碑、门禁拦截与一次升级。',
        inspectNodeTitle: '查看并修改一个执行节点',
        inspectNodeDesc: '选中画布上的执行节点，在右侧面板修改其工具与模型；完成后可在左侧「导出配方」分享。',
      },
      tutorialChapters: [
        {
          title: '1. 一分钟看懂 VibeBaton（大模型接力工厂）',
          summary: '把开发拆成流水线接力赛：规划、编码、测试、审校各司其职，只在关键节点花高阶模型额度。',
          points: [
            'L0（用户 + 架构模型）：在「蓝图」对齐需求与验收命令，在「验收」审阅战报并决定是否合入主分支。',
            'L1（规划师 & 里程碑审校）：把需求拆成带依赖关系的里程碑和任务，并在每个里程碑合入前把关整体验收。',
            'L2（核心执行与逐项审校）：负责核心任务、接管 L3 阻塞升级的任务，并逐项审查常规任务代码。',
            'L3（OpenCode Go 并发工人）：在独立 Git Worktree 沙盒目录里高并发开发常规模块，改错不会污染主工作区。',
            '机械门禁：先运行本地测试与静态检查拦截低级错误，通过后再交由 L2 审校，兼顾成本与质量。',
          ],
        },
        {
          title: '2. 在工作台跑第一个真实任务',
          summary: '真实开发在工作台完成，分为蓝图、施工、验收三步。点击顶栏「返回工作台」即可开始。',
          points: [
            '蓝图：选择项目目录并连接编程工具，与架构模型对齐需求（也可直接粘贴已有 RFC），确认团队与预算后点击「确认蓝图并开始施工」。',
            '施工：任务地图随进度实时更新，点击任意节点可查看执行详情；需要人工决策时将发送提醒。',
            '验收：审阅战报与文件变更，选择「批准并合并」或「要求修改」；合入后在主分支产生新提交前支持一键回滚。',
          ],
        },
        {
          title: '3. 新手常见问题排查（FAQ）',
          summary: '刚上手时最常见的几个问题。',
          points: [
            '问：实验室画布与真实运行有什么关系？答：实验室仅用于模拟推演，不会实际执行；真实运行的任务地图位于工作台「施工」页。如需沿用实验室阵容，可点击顶部横幅的「使用该阵容创建蓝图」。',
            '问：如何降低成本？答：在蓝图页启动栏点击「修改项目默认配置」，将预算档位设为「节省」；也可先在实验室使用「极简入门双层流」或「OpenCode Go 批量工厂」推演。',
            '问：半夜触发 429 限流或模型卡死怎么办？答：系统只把限流供应方送入冷却池，其他工具照常工作；同一任务多次不过会自动阶梯升档到更强模型。',
            '问：AI 是否会破坏 main 主分支？答：不会。所有改动均在隔离工作树与 dev 分支内进行，受文件路径白名单物理约束，最终须经人工（L0）确认方可合入主干。',
          ],
        },
      ],
      legendTiersTitle: '层级与职责说明',
      legendTiers: [
        { key: 'L0', name: 'L0 · 头脑风暴与终审', desc: '在开工前对齐规格需求，并在最终合并前由用户签字把关。' },
        { key: 'L1', name: 'L1 · 规划与里程碑评审', desc: '将主规格拆解为无环任务图，并在里程碑合入前把关质量。' },
        { key: 'L2', name: 'L2 · 核心攻坚与微观审校', desc: '负责核心架构编写、熔断升级接管以及常规任务的逐项审校。' },
        { key: 'L3', name: 'L3 · 并发批量执行', desc: '通过 OpenCode Go 高并发完成大量常规模块与单元测试开发。' },
        { key: 'GATE', name: '机械测试门禁', desc: '先运行本地单测与静态检查拦截低级缺陷，节省上层审校额度。' },
        { key: 'MERGE', name: '里程碑分支合入', desc: '自动校验文件改动白名单并执行工作树压缩合并。' },
      ],
      legendEdgesTitle: '连线颜色说明',
      legendEdges: [
        { tone: 'normal', name: '正常推进 / 校验通过', desc: '正常推进交接边（标有「通过」或「批准」；进行中为蓝色脉冲，已走过为中性实线）。' },
        { tone: 'retry', name: '本地自愈 / 退回修改', desc: '门禁失败或审校驳回时的退回路径。重试上限优先取连线的「最大循环」，未设置时取节点配置。' },
        { tone: 'escalate', name: '熔断升级专家接管', desc: '升级交接路径（标有「升级」），在低成本节点连续阻塞时自动转交专家级模型。' },
      ],
      shortcutsTitle: '常用快捷键',
      shortcuts: [
        { keys: 'Space', desc: '播放或暂停当前工作流动画回放' },
        { keys: '← / →', desc: '单步后退或前进一帧轨迹事件' },
        { keys: 'Delete / Backspace', desc: '删除当前选中的节点或连线' },
        { keys: 'Ctrl / ⌘ + K', desc: '打开命令面板，搜索页面和操作（全站）' },
        { keys: 'Alt + T', desc: '开关术语透镜（全站）' },
      ],
      dontShowAgain: '下次进入实验室时不再自动弹出',
      getStarted: '开始使用',
    },
    tour: {
      startTourButton: '开始导览',
      startTourBanner: '跟随高亮引导，1 分钟了解实验室主要区域。',
      stepProgress: (current, total) => `第 ${current} 步，共 ${total} 步`,
      next: '下一步',
      prev: '上一步',
      skip: '跳过',
      finish: '完成',
      clickHint: '点击高亮区域或「下一步」继续，导览结束后可自由操作。',
      steps: {
        'live-run-card': {
          title: '实时运行工作流',
          description: '在画布上跟踪选中运行的里程碑进度。',
          hint: '点击实时运行卡片打开对应的工作流。',
        },
        'budget-profile': {
          title: '预算档位',
          description: '为本地运行设置成本和思考强度偏好。',
          hint: '查看节省、均衡和质量优先三个档位。',
        },
        'recipe-plaza': {
          title: '工作流广场',
          description: '按项目类型或本机就绪状态筛选工作流预设。',
          hint: '导览结束后，点击任意预设即可加载至画布。',
        },
        'canvas-workspace': {
          title: '画布与回放',
          description: '查看和编辑工作流图，用下方回放条播放模拟。',
          hint: '导览结束后可选中节点编辑，或使用回放条体验推演。',
        },
        'demo-playback': {
          title: '真实开发回放',
          description: '离线状态下也可查看 VibeBaton 自举开发的真实运行记录。',
          hint: '结束后点「回放」加载记录，再逐步查看事件。',
        },
        'inspector-live-tab': {
          title: '推演与回放轨迹',
          description: '按时间顺序列出回放事件，点击即可跳转至对应步骤。真实运行请在工作台「施工」页查看。',
          hint: '导览结束后点击该页签即可查看轨迹。',
        },
        'start-real-run-btn': {
          title: '开始运行',
          description: '所有真实运行均从引导模式启动，启动前将展示团队、流程与预算供确认。',
          hint: '点击此按钮进入引导模式。',
        },
        'header-controls': {
          title: '顶栏',
          description: '提供返回工作台、教程、术语表、命令面板（Ctrl+K）与术语透镜入口；语言、主题与音效可在「设置」中调整。',
          hint: '可随时点击「教程」重新打开指南。',
        },
      },
    },
    tutorialDiagrams: {
      relayCaption: '从任务规划到人工终审的四层协作流程。',
      relayAria: '用户确定目标，规划师拆分任务，OpenCode Go 执行节点实现需求，机械门禁和代码审校通过后由用户终审合并。',
      guidedFlowCaption: '从制定蓝图到验收合并。',
      guidedFlowAria: '在蓝图中确定方案与团队，确认后启动施工，通过任务地图跟踪进度，最终审阅战报并决定是否合并。',
      sandboxCaption: '并行工作树与路径白名单保护主分支。',
      sandboxAria: '执行节点在隔离的 Git 工作树中修改代码，路径白名单回退越界改动，合入主分支前须通过人工终审。',
      l0User: 'L0 用户',
      l1Planner: 'L1 规划师',
      l3Workers: 'L3 OpenCode Go 批量执行',
      mechanicalGate: '机械门禁',
      l2Reviewer: 'L2 审校',
      finalMerge: 'L0 终审合并',
      budgetRecipe: '蓝图与团队',
      wizardGuards: '确认并开始施工',
      liveSync: '施工：任务地图',
      bilingualReport: '战报与验收合并',
      worktrees: '隔离的 Git 工作树',
      whitelistRevert: '路径白名单回退',
      mainBranch: '受保护的主分支',
    },
    recipePlaza: {
      title: '工作流广场',
      filters: {
        all: '全部',
        ready_on_host: '本机就绪',
        same_family: '单一厂商',
        bulk_batch: '批量处理',
        small_project: '小型项目',
        audit: '审计',
        panel: '会诊协作',
      },
      hostReady: '本机就绪',
      hostMissing: '本机未就绪',
      costTiers: { low: '费用低', medium: '费用中', high: '费用高' },
    },
    budgetProfile: {
      label: '预算档位',
      options: {
        eco: { label: '节省', tooltip: '优先选择成本较低的模型和思考强度。' },
        balanced: { label: '均衡', tooltip: '根据任务平衡成本与思考强度。' },
        max_quality: { label: '质量优先', tooltip: '优先选择能力更强的可用模型和更高的思考强度。' },
      },
    },
    pricing: {
      title: '模型单价',
      openButton: '模型单价',
      syncButton: '立即同步官方价',
      lastSynced: '最近同步',
      neverSynced: '尚未同步',
      autoSyncEvery24h: '每 24 小时自动同步',
      stale: '缓存已过期',
      syncing: '正在同步价格…',
      syncFailed: '官方价格同步失败',
      columns: {
        model: '模型',
        source: '来源',
        input: '输入',
        cached: '缓存输入',
        output: '输出',
        actions: '操作',
      },
      unit: '美元 / 百万 Token',
      sourceCustom: '自定义',
      sourceOfficialCache: '官方缓存',
      sourceBuiltin: '内置官方价',
      edit: '编辑',
      save: '保存',
      cancel: '取消',
      resetToOfficial: '恢复官方价',
      invalidNumber: '请输入大于或等于 0 的数字。',
      saved: '单价已保存',
      saveFailed: '保存自定义单价失败',
      close: '关闭',
      searchLabel: '搜索模型',
      searchPlaceholder: '输入模型关键词筛选，例如 claude、gemini、gpt...',
      clearSearch: '清空',
      searchCount: (shown, total) => (shown === total ? `共 ${total} 个模型` : `匹配 ${shown} / ${total} 个`),
      noMatches: '没有匹配该关键词的模型。',
      previousPage: '上一页',
      nextPage: '下一页',
      pricePage: (page, total) => '第 ' + page + ' / ' + total + ' 页',
    },
    nodeReadiness: {
      statuses: { ready: '就绪', cooldown: '冷却中', missing: '缺失' },
      doctorButton: '测试连通（5 秒）',
      demoResultNote: '演示模式，结果为模拟',
      doctorTimeout: '探测在 5 秒后超时。',
      latency: (milliseconds) => `延迟 ${milliseconds} 毫秒`,
      installHint: '配置提示',
      dshInstallHint: '请安装 DeepSeek Harness CLI 并配置 DeepSeek Harness 网关密钥。',
      pinModelOverride: '固定模型覆盖设置',
    },
    credentials: {
      title: '凭据设置',
      keyLabels: {
        GEMINI_API_KEY: 'Gemini API 密钥',
        DEEPSEEK_API_KEY: 'DeepSeek API 密钥（DeepSeek Harness）',
        OPENAI_API_KEY: 'OpenAI API 密钥',
        OPENCODE_API_KEY: 'DeepSeek Harness 网关密钥',
        ANTHROPIC_API_KEY: 'Anthropic API 密钥',
        CLAUDE_CODE_OAUTH_TOKEN: 'Claude Code 长期令牌（claude setup-token 生成）',
        VIBEBATON_ASSISTANT_API_KEY: '助手 API 密钥（HTTP 端点）',
      },
      save: '保存',
      clear: '清除',
      help: '仅保存在本机，不写入仓库，保存后脱敏显示。「检查」仅发起只读校验，不消耗额度。',
      notSet: '未设置',
      fromEnv: '已由环境变量提供',
      savedAs: '已保存',
      set: '设置',
      replace: '更换',
      cancel: '取消',
      placeholder: '粘贴密钥或令牌',
      savedToast: '凭据已保存',
      clearedToast: '凭据已清除',
      check: '检查',
      checking: '正在检查…',
      verify: {
        valid: '有效',
        invalid: '无效：请核对密钥是否正确或已失效',
        unknown: '无法确认',
        not_set: '未设置',
        unsupported: '此密钥无法在线检查',
      },
      reasons: {
        network: '无法连接服务，请检查网络或代理配置',
        rate_limited: '请求过于频繁，稍后再试',
        unexpected_status: '服务返回了意外的响应',
        workspace_required: '密钥已通过认证，但调用时必须指定工作区。请在下方填写 Anthropic 工作区 ID 后再检查',
        no_endpoint: '助手未设置 HTTP 端点',
      },
      workspace: {
        label: 'Anthropic 工作区 ID',
        help: '仅组织级 Anthropic 密钥需要，可在 Claude 控制台 Workspaces 页复制（以 wrkspc_ 开头）。仅存本机，仅用于请求 api.anthropic.com。',
        placeholder: '例如 wrkspc_...',
        saved: '工作区 ID 已保存',
        cleared: '工作区 ID 已清除',
      },
    },
    wizard: {
      fields: {
        goal: '目标',
        constraints: '约束',
      },
      readinessScore: (score) => `就绪评分 · ${score}/100`,
      warnings: {
        title: '警告',
        missingSections: '缺少的 RFC 章节',
        missingVerificationCommand: '添加验证命令以自动检查运行结果。',
        unsafeForOvernight: '请处理就绪检查发现的问题，再启动通宵运行。',
        ambiguityMarker: (marker) => `用具体要求替换含义不明确的标记「${marker}」。`,
        questionInHeading: '请将 RFC 标题中的问题改写为明确的要求。',
        shortGoal: '目标描述请不少于 40 字。',
        unnumberedAcceptance: '请为每条验收标准编号。',
      },
      runModes: { overnight: '通宵无人值守', interactive: '交互式' },
    },
    guided: {
      m3: GUIDED_M3_ZH,
      limits: {
        title: '运行上限',
        none: '不设上限',
        unavailable: '无法读取项目运行上限。',
        description: '运行触及上限时将自动暂停并等待人工处理，修改将在下次启动或恢复运行时生效。',
        fields: {
          max_invocations: '模型调用次数',
          max_model_minutes: '模型工作分钟数',
          max_reported_cost_usd: '已上报费用上限（美元）',
        },
        costHint: '填 0 或留空表示不设上限。费用仅统计模型主动上报的部分。',
        save: '保存运行上限',
        saved: '运行上限已保存。',
        invalidWhole: (field) => `${field}必须是不小于 0 的整数。`,
        invalidNumber: (field) => `${field}必须是不小于 0 的数字。`,
        value: {
          max_invocations: (n) => `${n} 次调用`,
          max_model_minutes: (n) => `${n} 分钟模型工作时间`,
          max_reported_cost_usd: (usd) => `${usd} 已上报费用`,
        },
        usage: {
          max_invocations: (used, max) => `已用 ${used} / ${max} 次调用`,
          max_model_minutes: (used, max) => `已用 ${used} / ${max} 分钟模型工作时间`,
          max_reported_cost_usd: (used, max) => `已上报费用 ${used} / ${max}`,
        },
        unreported: (n) => `${n} 次调用未上报费用`,
        badge: '触及上限',
        pause: {
          max_invocations: (used, max) => `已触及调用次数上限并暂停：已用 ${used} / ${max} 次调用。`,
          max_model_minutes: (used, max) => `已触及模型工作时间上限并暂停：已用 ${used} / ${max} 分钟。`,
          max_reported_cost_usd: (used, max) => `已触及已上报费用上限并暂停：已上报 ${used}，上限 ${max}。`,
        },
        resume: {
          max_invocations: (n) => `继续运行并再允许 ${n} 次调用`,
          max_model_minutes: (n) => `继续运行并再允许 ${n} 分钟模型工作时间`,
          max_reported_cost_usd: (usd) => `继续运行并再允许 ${usd} 已上报费用`,
        },
        resumeRemoved: '继续运行（该上限已移除）',
      },
      workbench: {
        stepsAria: '引导步骤',
        waitingForRun: '正在启动施工，计划就绪后将显示任务地图…',
        nodeHint: '点击任意节点或连线查看详情',
        pausedBanner: '运行已暂停，可随时继续或停止并重新规划。',
        executorRecoveredBanner: '后台进程意外中断，已暂停并保留进度，点击「继续运行」可断点续跑。',
        archivedNotice: '已归档，当前为只读状态',
        resumeRun: '继续运行',
        currentTeamPrefix: '当前团队：',
      },
      steps: [
        { title: '蓝图', hint: '描述目标需求，与架构模型敲定实施方案。' },
        { title: '施工', hint: '实时追踪各模型规划、编码、测试与评审进度。' },
        { title: '验收', hint: '审查产出与验证证据，决定是否合入主分支。' },
      ],
      setup: {
        pickFolder: '选择项目文件夹',
        applyPath: '打开',
        resetPath: '恢复默认',
        pathPlaceholder: '或粘贴文件夹路径，按回车打开',
        currentFolder: '当前项目文件夹',
        browsing: '正在打开文件夹选择窗口……',
        switchingFolder: '正在切换项目文件夹并扫描工具……',
        initializingGit: '正在开启版本记录……',
        gitReady: '版本记录已开启，每一处改动都可审阅、可撤销。',
        gitMissing: '当前文件夹尚未开启版本记录。开启后，每处改动均可审阅与撤销。',
        initGit: '开启版本记录',
        firstCommitMissing: '项目尚无初始提交，需先创建一个空提交作为起点（不会改动现有文件）。',
        createFirstCommit: '创建初始存档',
        creatingFirstCommit: '正在创建初始存档…',
        firstCommitDone: '初始存档已创建。',
        continueNeedsHistory: '先完成上方的版本记录准备，才能开始施工。',
        nextStepNote: '生成蓝图后会按项目规模推荐团队，届时可随时调整或套用已保存阵容。',
        scanClis: '扫描 AI 编程工具',
        aiTools: 'AI 编程工具',
        checkingStatus: '检测中',
        rescan: '重新扫描',
        scanning: '正在扫描本机……',
        scanSummary: (ready, total) => `已就绪 ${ready}/${total}`,
        filterAll: '全部',
        filterReady: '已就绪',
        filterNeedsSetup: '待配置',
        install: '安装',
        installing: '正在安装……',
        installConsent: '允许 VibeBaton 执行以下安装命令：',
        login: '登录',
        openingLogin: '正在打开登录窗口……',
        needsLogin: '需要登录',
        ready: '已就绪',
        loginUnverified: '未核实登录',
        loginUnverifiedForTool: (tool) => `${tool}：未核实登录`,
        missing: '未安装',
        keysMissing: '缺少密钥',
        keysJoiner: '或',
        downloadPrereq: (name) => `下载 ${name}`,
        installPrereq: (name) => `安装 ${name}`,
        prereqInstallNote: '执行后将接受软件包的许可协议，系统可能要求确认权限',
        prereqRestartNeeded: '已安装，重启 Studio 后生效',
        tiers: { official: '官方', community: '社区' },
        lineupReady: '阵容已就绪。',
        lineupMissing: '请至少安装并登录一个 AI 编程工具以组建阵容。',
        presetAllProvider: (provider) => `全部使用 ${provider}`,
        customizeRoles: '自定义角色分工',
        hideCustomizeRoles: '收起角色分工',
        resetLineup: '恢复推荐搭配',
        customBadge: '已自定义',
        useLineup: '进入下一步：共创蓝图',
        useCustomLineup: '使用当前搭配，进入下一步',
        savedProfilesTitle: '已保存的阵容',
        saveProfilePlaceholder: '给当前阵容命名（如 Ultra 主力 + Codex 攻坚）',
        saveProfileButton: '保存分工方案',
        savingProfile: '正在保存…',
        profileSaved: (name) => `已保存分工方案「${name}」。`,
        profileApplied: (name) => `已切换为「${name}」分工方案。`,
        deleteProfileAria: (name) => `删除已保存的阵容 ${name}`,
        lastUsedBadge: '上次使用',
        lastUsedNamedBadge: (name) => `上次使用：${name}`,
        installedDone: '安装完成并已重新扫描。',
        folderSelected: '项目文件夹已切换。',
        gitEnabledDone: '版本记录已开启。',
        effortUnverified: '未经核实',
        effortUnverifiedTitle: '未能获取工具或服务方规格，当前档位为保守默认值。',
        savedTeamCorrected: (changes) => `已保存团队中存在不支持的思考强度配置，已自动调整：${changes}。`,
        apiKeysTitle: 'API 密钥（可选，使用 API 时在此配置）',
        apiKeysSummary: (configured, total) => `已配置 ${configured}/${total}`,
        apiKeysShow: '配置 API 密钥',
        apiKeysHide: '收起 API 密钥',
        apiKeysNote: '可在此直接配置各平台 API 密钥以替代命令行登录。密钥仅存本机，不会写入仓库。',
        apiKeyPlaceholder: '粘贴 API 密钥……',
        apiKeySaving: '正在保存并重新扫描……',
        apiKeySaved: 'API 密钥已更新，已重新扫描团队。',
        apiKeyEnvSource: '环境变量',
        apiKeyMissing: '未设置',
        needsApiKeyForTeam: (envKey) => `已安装，缺少 ${envKey}：在「设置 → 工具与服务」配置后即可加入团队。`,
        configureApiKeyAction: '配置 API 密钥',
        teamNeedsApiKeyNote: (names, keys) => `已安装 ${names}，缺少 ${keys}：在「设置 → 工具与服务」配置后即可选用。`,
        syncModels: '检查最新模型',
        syncingModels: '正在检查更新…',
        modelsSyncedDone: (added) => (added > 0 ? `已检查模型库，新增 ${added} 个模型。` : '模型库已是最新。'),
        modelsDailyHint: '每天自动检查一次最新模型，已下架的模型会自动移除。',
        modelsSyncFailed: '模型列表更新失败，暂显示上次缓存版本，后续将每小时自动重试。',
        providerColumnLabel: '提供方',
        modelColumnLabel: '模型',
        effortColumnLabel: '思考强度',
        modelGroupLatest: '最新推荐模型',
        modelGroupLegacy: '更多可选模型',
        effortUnsupported: '该工具不支持调整思考强度。',
        speedFast: '快速',
        speedFastHint: '回复约快 2 倍，消耗更多订阅额度。',
      },
      brainstorm: {
        openTitle: '简要描述目标需求',
        openHint: '无需一次写全，系统将逐步提问补全细节。',
        examplesTitle: '或从示例开始：',
        moreExamples: '更多灵感',
        inputPlaceholder: '例如：加一个按钮，把订单列表导出成表格',
        inputHint: 'Enter 发送，Shift+Enter 换行',
        send: '发送',
        notSure: '暂不确定，由 AI 拟定',
        typewriter: '打字效果',
        restart: '重新开始',
        restartConfirm: '确认清空本次对话与蓝图草稿？',
        restartConfirmBody: '清空后无法恢复，进行中的运行不受影响。',
        restartConfirmAction: '清空并重新开始',
        waitUnderstanding: '正在分析需求…',
        waitDrafting: '正在整理蓝图，通常需要 10–40 秒…',
        waitSlow: '耗时较长，仍在整理中…',
        blueprintTitle: '蓝图',
        emptyCard: '随着需求明确，蓝图条目将逐步生成。',
        progress: (clear, total) => `已明确 ${clear}/${total}`,
        progressAssumed: (count) => `，AI 默认假设 ${count} 项`,
        items: {
          what: '目标功能',
          who: '目标用户',
          scope: '功能范围',
          limits: '修改边界',
          done: '验收标准',
        },
        statuses: { clear: '已明确', assumed: 'AI 默认假设', open: '待明确' },
        editItem: '修改',
        editPrefill: (item) => `关于「${item}」，调整为：`,
        assumptionsTitle: '以下为 AI 默认假设，开工前请核对，有误可点击对应项修改。',
        notReadyMissing: (items) => `尚有待明确项：${items}。`,
        notReadyCheck: '缺少验收方式（如测试命令），请补充或由 AI 代为拟定。',
        notReadyLineup: '请先在「工作区」连接一个 AI 工具，再开工。',
        offlineNotice: '暂无可用 AI 工具，当前蓝图仅基于输入原文整理。连接工具后可继续细化。',
        liveFailed: (reason) => `本次 AI 响应失败，以下为基于输入原文整理的草稿。原因：${reason}`,
        retry: '重试',
        confirmLaunch: '确认蓝图并开始施工',
        launching: '正在启动施工…',
        showRfc: '查看技术文档',
        hideRfc: '收起技术文档',
      },
      crossReview: {
        switchLabel: '交叉复核',
        ineligibleReasons: {
          single_model: '交叉复核需至少两种不同模型，请在上方「调整专家」中更换其中一位的模型。',
          too_many_models: '交叉复核最多支持三种模型。',
          ineligible: '交叉复核需配置 1 个就绪的汇总模型及 2–3 种不同模型。',
        },
        title: '开启交叉复核',
        seats: '参与的专家',
        synthesizer: '汇总模型',
        plannedCallsChange: (before, after) => `计划调用 ${before} -> ${after} 次`,
        limitsInEffect: '运行上限',
        costNote: '各模型需额外审阅一轮其他专家报告，将增加 token 或订阅额度消耗。',
        confirmEnable: '确认开启',
        cancel: '取消',
        planChanged: '交叉复核计划已变更，请确认更新后的计划。',
        endorse: '支持',
        challenge: '质疑',
        notReviewed: '未复核',
        codeContentUnverified: '代码内容未核实',
        synthesizerVerdict: '综合裁决',
      },
      pasteRfc: {
        title: '已有方案（RFC）？直接粘贴导入',
        editTitle: '在原方案（RFC）基础上直接修改',
        hint: '支持直接输入、粘贴，或拖入 .md / .txt 文件，实时校验无需对话。',
        switchToPaste: '改为粘贴 RFC',
        switchToEdit: '直接修改原 RFC',
        switchToChat: '改为对话描述',
        previewTitle: '预览',
        previewEmpty: '粘贴或输入后，文档预览将在此显示。',
        reviewDraftLaunch: '使用当前草稿准备启动',
        recommending: '正在根据文档推荐团队…',
        recommendFailed: '未能根据文档推荐团队。',
        retry: '重试',
        dropTooLarge: '文件过大，请拖入 256 KB 以内的文本文件。',
        dropNotText: '仅支持拖入文本文件（.md 或 .txt）。',
        draftActions: {
          formatWithModel: '用模型整理 RFC',
          fillTemplate: '填入模板',
          appendMissingSections: '补齐缺失章节',
          viewTemplate: '查看模板',
          copyTemplate: '复制模板',
          copyFormattingPrompt: '复制整理提示词',
          carryDraftIntoChat: '带草稿转入对话',
          clipboardUnavailable: '剪贴板不可用，请手动选择并复制文本。',
          templateAlreadyComplete: '五个模板章节均已存在。',
        },
        format: {
          start: '开始整理',
          elapsedSeconds: (seconds) => `正在整理，已用 ${seconds} 秒`,
          adopt: '采用',
          downloadMd: '下载 .md',
          restoreOriginal: '恢复原稿',
          confirmRestoreTitle: '恢复原稿？',
          confirmRestoreBody: '恢复原稿会覆盖采用预览后手动修改的内容。',
          noReadyModel: '当前无就绪模型。',
          failed: '整理失败，请重试。',
        },
      },
      nodeDetail: {
        title: '任务详情',
        summary: '执行摘要',
        model: '模型',
        elapsed: '耗时',
        cost: '成本',
        tests: '测试',
        changedFiles: '改动的文件',
        verdict: '评审结论',
        close: '关闭',
        backToOverview: '返回运行总览',
        loadFailed: '任务详情加载失败',
        statuses: {
          PENDING: '待运行',
          RUNNING: '运行中',
          GATE_CHECKING: '门禁检查中',
          REVIEWING: '评审中',
          COOLDOWN: '限流冷却中',
          WAITING_HUMAN: '待人工决策',
          PASSED: '已通过',
          FAILED: '失败',
          SKIPPED: '已跳过',
        },
        testStatuses: {
          passed: '已通过',
          failed: '未通过',
          not_run: '尚未运行',
          not_configured: '未配置测试命令',
        },
        verdicts: {
          PASS: '通过',
          MINOR_FIX: '建议小幅修改',
          MAJOR_REWORK: '需要返工',
          PLAN_AMENDMENT: '需要调整计划',
        },
      },
      decision: {
        title: '待人工决策',
        submit: '提交决定',
        submitApprove: '批准',
        submitReject: '拒绝并暂停运行',
        submitting: '正在提交…',
        noteLabel: '给团队的备注（可选）',
        kindPlanAmendment: '范围限制：任务需求超出允许修改的文件范围',
        kindMergeConflict: '合并冲突：需要人工确认如何处理',
        kindGeneral: '需要人工确认',
        gatePassed: '门禁已通过',
        gateFailed: '门禁未通过',
        progressLabel: '审校小结',
        blockerLabel: '阻塞原因',
        allowedPathsLabel: '允许修改的文件范围',
        suggestedFixLabel: '审校建议',
        detailsToggle: (count: number) => `审校指出的问题（${count} 项）`,
        exemptLead: (version: number) => `按新审批策略（版本 ${version}），以下卡点已自动放行，无需逐项批准：`,
        authExpired: {
          unknownTool: '该提供方',
          login: (tool, command) => `${tool} 登录已失效：请在终端运行 \`${command}\` 后点击「继续」`,
          apiKey: (tool, key) => `${tool} 登录已失效：请检查 ${key} 后点击「继续」`,
          relogin: (tool) => `${tool} 登录已失效：请重新登录后点击「继续」`,
          stillNotReady: '仍未登录',
        },
        gateEnvironmentError: {
          notice: (command, reason) => `门禁命令 ${command} 启动失败（${reason}），请排除故障后点击「继续」。`,
        },
        planSignoff: {
          title: '规划已完成',
          hint: '开工前可在画布点击任务或里程碑调整模型，确认无误后即可开始施工。',
          approve: '确认并开始施工',
          approveHint: '按当前模型设置开始第一个任务。',
          reject: '先暂停',
          rejectHint: '运行会暂停。之后继续运行时直接开始施工，不再询问。',
          effect: '按当前规划开始施工。',
          back: '返回规划确认',
        },
      },
      relay: {
        legendAria: '连线的含义',
        legendRecorded: '实线：已实际发生',
        legendPlanned: '虚线：计划路径（尚未触发）',
        drawerAria: '所选对象的说明',
        details: '技术细节',
        unknown: '未知',
        notRecorded: '未记录',
        handoffsFailed: '交接记录加载失败，暂以虚线显示计划路径。',
        retry: '重试',
        failureRecovery: {
          retryWithModel: '换模型重试',
          confirmTitle: '确认换模型重试',
          modelLabel: '模型',
          effortLabel: '思考强度',
          modelNoteLabel: '给模型的说明（可选）',
          scopeNote: '仅本次重试改用所选模型，后续任务保持原模型分工。',
          submitRetry: '用所选模型重试',
          cancel: '取消',
          failedSuffix: '（上次失败）',
          manualTakeover: '人工接手',
          noWorktreeHint: '尚未准备接手目录。创建后可在本地修改并提交，再交还继续运行。',
          prepare: '准备接手目录',
          preparing: '准备中...',
          worktreePath: '接手目录',
          milestoneBranch: '里程碑分支',
          copy: '复制',
          copied: '已复制',
          status: {
            invalidBase: '当前分支或基准与里程碑分支不一致，请切回原里程碑分支后再交还。',
            dirty: (count) => `检测到 ${count} 个未提交文件。请先提交或还原改动后再交还。`,
            ahead: (count) => `检测到 ${count} 个新提交，可以交还并继续运行。`,
            awaitingCommit: '在该目录修改并提交（git commit）后点击「交还并继续」，将从自动检查和里程碑评审恢复运行。',
          },
          reviewNoteLabel: '给里程碑评审的说明（可选）',
          refresh: '刷新状态',
          handBack: '交还并继续',
          errors: {
            WORKTREE_DIRTY: '接手目录有未提交的改动。请先提交或还原改动后再继续。',
            NO_HANDOFF_COMMIT: '请在接手目录提交改动后再交还。',
            INVALID_HANDOFF_BASE: '当前分支或基准与里程碑分支不一致，请切回原里程碑分支后再交还。',
            RUN_NOT_FAILED: '当前运行已离开失败状态，请刷新状态。',
            RUN_BUSY: '当前运行正在处理任务或等待决策，请查看运行状态后再试。',
            HANDOFF_UNAVAILABLE: '当前运行无法人工接手。',
            PROVIDER_NOT_READY: '所选模型的提供方尚未就绪。请选择其他模型，或在「工作区」检查连接。',
            INVALID_INPUT: '输入参数无效（说明最多 4,000 字），请检查后再试。',
          },
        },
        nodeModels: {
          taskTitle: '任务模型',
          milestoneTitle: '里程碑模型',
          taskHint: '修改将在任务启动时生效。',
          milestoneHint: '改动从下一次评审或修复起生效。',
          executeModel: '执行模型',
          taskReviewModel: '逐任务评审模型',
          taskReviewNote: '仅在该任务启用逐任务评审时生效。',
          reviewModel: '评审模型',
          fixModel: '修复模型',
          model: '模型',
          effort: '思考强度',
          useDefault: '沿用默认',
          apply: '应用',
          reset: '恢复默认',
          saveFailed: '未能保存模型设置。',
          errors: {
            NODE_NOT_EDITABLE: '任务已开始或里程碑已结束，无法再修改模型。',
            RUN_STALE: '本次运行已结束，无法修改模型。',
            RUN_SUPERSEDED: '本次运行已被新运行替代，无法修改模型。',
            PROVIDER_NOT_READY: '该工具尚未就绪，请在「工作区与工具」中检查后重试。',
            unknown_provider: '当前项目未配置该工具。',
            http_provider_cannot_edit: '该模型仅支持评审，无法执行任务或修复，请更换其他模型。',
            invalid_model: '该模型或思考强度不可用，请从列表中重新选择。',
            invalid_request: '无法应用本次修改，请刷新后重试。',
          },
        },
        decisionTitle: (taskId) => `任务 ${taskId} 待人工决策`,
        replyToTask: (taskId) => `回复任务 ${taskId}`,
        inRun: '运行',
        viewingRun: '正在查看运行',
        backToCurrent: '回到当前运行',
        backToBlueprint: '回到蓝图',
        loadingRun: (shortId) => `正在读取运行 ${shortId}…`,
        loadRunFailed: (shortId) => `无法加载运行 ${shortId}。`,
        runDecisionTitle: (shortId) => `运行 ${shortId} 待人工决策`,
        runDecisionMilestone: (milestoneId) => `里程碑 ${milestoneId} 评审待人工裁决。`,
        runDecisionHint: '批准后继续运行，驳回将暂停。',
        approveRun: (shortId) => `批准并继续运行 ${shortId}`,
        rejectRun: (shortId) => `驳回并暂停运行 ${shortId}`,
        overview: {
          title: '运行总览',
          statuses: {
            PLANNING: '团队正在规划工作。',
            RUNNING: '团队正在完成各项任务。',
            WAITING_HUMAN: '等待人工决策。',
            PAUSED: '运行已暂停。',
            FAILED: '运行因异常中止。',
            READY_FOR_FINAL_GATE: '施工已完成，等待最终验收。',
            COMPLETED: '运行已结束。',
            SUPERSEDED: '本次运行已被新运行取代。',
          },
          statusOther: (status) => `当前状态：${status}`,
          tasksDone: (done, total) => `已完成 ${done} / ${total} 个任务`,
          holder: (names) => `正在进行：${names}`,
          noHolder: '当前无进行中的环节',
          runId: '运行 ID',
          runStatus: '状态代码',
          pauseRun: (shortId) => `暂停运行 ${shortId}`,
          resumeRun: (shortId) => `继续运行 ${shortId}`,
          stopRun: (shortId) => `停止运行 ${shortId} 并回到蓝图`,
          exportCase: '导出脱敏案例',
          planLint: {
            title: '计划体检',
            warnings: '警告',
            info: '提示',
            undetermined: '未能判定',
            none: '未发现问题',
            noRecord: '本次运行无计划体检记录',
            relinted: '计划变更后重新体检',
            failed: '计划体检出错',
            expand: '展开',
            collapse: '收起',
            checks: {
              verify_scope: '验证命令超出白名单',
              criterion_unscheduled: '绑定命令未安排运行',
              criterion_unbound: '验收条件未绑定',
              parallel_overlap: '并行任务白名单重叠',
              empty_scope: '白名单为空',
            },
          },
        },
        panelTrace: {
          loading: '正在读取会诊记录…',
          loadFailed: '会诊记录读取失败。',
          noRecord: '本次运行无结构化会诊记录。',
          noRecordForMember: '会诊记录中无该专家条目。',
          failedTitle: '该专家调用失败。记录的错误：',
          noErrorRecorded: '未记录错误信息。',
          unstructured: '报告格式不规范，无法拆分为提议，以下为原文：',
          reportUnavailable: '报告文件无法读取。',
          truncated: (bytes) => `仅显示前 200,000 字节（共 ${bytes} 字节）。`,
          headings: {
            finding: '发现',
            recommendation: '建议',
            risk: '风险与未决问题',
          },
          noneUnderHeading: '无',
          citedPaths: '引用路径',
          notFound: '未找到',
          byline: '综合裁决：',
          adoptedIn: (topic) => `在「${topic}」中采纳`,
          turnedDownIn: (topic) => `在「${topic}」中未采纳`,
          conflictIn: (topic) => `在「${topic}」中同时被列为采纳与未采纳，记为无效`,
          notReferenced: '综合裁决未引用',
          reasonLabel: '理由：',
          noReason: '未给出理由。',
          fullReport: '完整报告',
          decisionsMissing: '综合裁决没有返回决策清单，主规格按原文使用。',
          decisionsMalformed: '综合裁决返回的决策清单无法解析，主规格按原文使用。',
          decisionsErrorLabel: '决策清单错误',
          decisionsHaveInvalid: '部分决策引用了不存在的提议，已标为无效。',
          noDisagreement: '未记录任何分歧。',
          disagreementsTitle: '分歧',
          otherDecisionsTitle: '其他决策',
          decisionLabel: '决定：',
          ruleLabel: '依据规则：',
          rules: {
            code_truth_and_security: '已核实的代码事实与安全',
            simplicity: '简单优先',
            ux_refinement: '体验打磨',
            project_rule: '项目仲裁规则',
            unspecified: '未说明',
          },
          sideAdopted: '已采纳',
          sideTurnedDown: '未采纳',
          noneAdopted: '未采纳任何提议。',
          invalidRefsTitle: '无效的提议引用',
          invalidRole: {
            adopted: '列为采纳，但无此提议',
            turned_down: '列为未采纳，但无此提议',
            conflict: '同时列为采纳与未采纳',
          },
          openProposal: (id, perspective) => `打开 ${perspective} 的提议 ${id}`,
          masterSpecTitle: '主规格',
          masterSpecUnavailable: '主规格文件无法读取。',
          countsLine: (proposals, decisions, disagreements) =>
            `${proposals} 条提议，${decisions} 项决策，${disagreements} 处分歧`,
        },
        node: {
          states: {
            idle: '未开始',
            active: '正在进行',
            passed: '已完成',
            retrying: '正在重试或已暂停',
            escalated: '已升级至高阶评审',
            failed: '失败',
          },
          kinds: {
            router_node: '按任务级别分派执行者',
            gate_node: '运行自动检查，通过后继续',
            planner_node: '将蓝图拆解为任务图',
            reviewer_node: '评审里程碑内已完成的任务',
            human_gate_node: '合入主分支前的最终人工验收',
            worker_node: '制定计划前提供专家意见',
            merge_node: '汇总各位专家意见作为规划输入',
          },
          status: '状态',
          role: '角色',
          cost: '成本',
          portsTitle: '连接端口',
          ports: {
            in: '接收上一步的工作。', fix: '接收退回修改的工作。',
            dag: '传出任务地图。', critical: '分派关键任务。', routine: '分派常规任务。',
            rfc: '传出书面方案。', out: '将结果传递至下一步。',
            pass: '检查通过，可以继续。', approve: '评审通过。',
            fail: '检查失败，需要处理。', reject: '评审驳回。',
            minor_fix: '退回做小幅修改。', escalate: '交给更高层级评审。',
          },
          skippedInLean: '精简流程已跳过（未调用规划模型）',
          notCalled: '未调用',
          noModelCall: '无模型调用',
        },
        handoff: {
          eyebrow: '交接',
          recorded: (time) => `已记录交接 · ${time}`,
          unknownStatus: '暂无交接记录',
          recordedSummary: (from, to) => `${from} 已移交至 ${to}。`,
          unknownSummary: '此为计划路径，尚未触发实际交接。',
          deliverables: '模型调用',
          sides: { from: '交出方', to: '接手方' },
          callStatus: '结果',
          viewPrompt: '查看提示词',
          viewOutput: '查看输出',
          loading: '正在读取…',
          truncated: '仅展示前段内容。',
          changedFiles: '改动文件',
          noChangedFiles: '无改动文件',
          gates: '门禁',
          noReceipts: '无门禁回执',
          exitCode: (code) => `退出码 ${code}`,
          couldNotRun: (reason) => `无法运行：${reason}`,
          receiptPassed: '通过',
          receiptFailed: '失败',
          scopes: { task: '任务检查', milestone: '里程碑门禁', merge: '合并门禁', final: '终审' },
          outputTail: '输出末尾',
          review: '评审结论',
          reviewer: '评审方',
          takeover: '当前进展',
          takeoverStatus: '状态',
          takeoverHolder: '负责者',
          blocked: '最近一次错误',
          noBlocked: '无错误记录',
        },
      },
      evidence: {
        title: '验收条件与证据',
        plainGuide: '对照验收条件与检查证据：绿标为门禁通过，红标为失败，灰标需人工确认。',
        plainLabel: '通俗说明：',
        note: '仅当验收条件明确提及命令或文件时才自动关联。',
        summary: (passed, failed, total, environmentError) => `共 ${total} 条验收条件：${passed} 条门禁通过`
          + (failed > 0 ? `，${failed} 条门禁失败` : '')
          + (environmentError && environmentError > 0 ? `，${environmentError} 条因环境异常未运行` : ''),
        criterion: '验收条件',
        evidenceColumn: '证据',
        states: {
          receipt_passed: '门禁回执：通过',
          receipt_failed: '门禁回执：失败',
          receipt_environment_error: '环境无法运行',
          files_only: '仅有改动文件',
          not_linked: '未关联',
          bound_not_run: '已绑定但未运行',
        },
        passedNote: '关联检查已全部通过。',
        failedNote: '自动检查未通过，可查看详情或勾选发起修改。',
        environmentErrorNote: '检查因环境异常未能启动，请修复环境后重跑。',
        filesOnlyNote: '已改动相关文件，但未经自动检查验证。',
        notLinkedNote: '未关联自动检查，请人工核对效果。',
        boundNotRunNote: '已绑定检查命令，本次运行尚未执行。',
        exitCodeOkHint: '（正常）',
        exitCodeFailHint: '（报错）',
        plainTokens: {
          testCommand: '自动化测试',
          buildCommand: '构建或代码检查',
          apiCall: '后台接口',
          file: '相关文件',
          command: '自动检查命令',
        },
        boundCommands: '已绑定命令：',
        proposalAwaiting: '模型提议，等待确认',
        confirmBinding: '确认绑定',
        confirmFailed: '绑定确认失败。',
        tickRow: (index) => `勾选第 ${index} 条发起返工`,
        requestChangesForTicked: '针对勾选条件要求修改',
        changeNoteHeader: '需处理的验收条件：',
        runLevelFiles: '运行级改动文件',
        runLevelFilesNote: '以下文件在本次运行中被改动，但未在上方验收条件中明确提及。',
        noRunLevelFiles: '无。',
        openTask: (taskId) => `任务 ${taskId}`,
        receipts: (count) => `回执（${count}）`,
        files: '文件：',
        runLevel: '运行级回执',
        runLevelNote: '本次已执行、但未直接关联具体验收条件的检查。',
        noRunLevel: '无。',
        noCriteria: '本次运行蓝图中无编号验收条件。',
        noRfc: '未能读取本次运行保存的蓝图，无法列出验收条件。',
        noReceiptsAtAll: '本次运行无门禁检查记录，所有条件均需人工核对。',
        loading: '正在读取证据…',
        failed: '证据加载失败。',
        retry: '重试',
      },
      dock: {
        aria: '运行动态',
        expand: '展开',
        collapse: '收起',
        noEvents: '暂无事件',
        tabsAria: '运行动态视图',
        tabs: { timeline: '时间线', terminal: '模型调用', gates: '门禁', relay: '接力泳道' },
        timelineLimit: (limit) => `只显示最近 ${limit} 条事件`,
        terminalNote: (limit) => `只含最近 ${limit} 条事件里的调用`,
        noCalls: '当前事件中无模型调用',
        output: '输出',
        prompt: '提示词',
        viewMarkdown: '排版',
        viewRaw: '原文',
        viewModeAria: '输出显示模式',
        gatesNote: '本次运行的门禁结果',
        gatesFailed: '门禁回执加载失败。',
        relayNote: '各模型调用时间线',
        relayFailed: '无法加载接力泳道时间线。',
      },
      signOff: {
        title: '最终验收',
        testsPassed: '全部任务已完成',
        testsSummary: (passed, total) => `${passed}/${total} 个任务已完成`,
        changedFiles: '改动的文件',
        battleReport: '打开战报',
        approve: '批准并合并',
        approveInto: (branch) => `批准并合并到 ${branch}`,
        revise: '要求修改',
        reviseNote: '填写修改意见（必填）',
        reviseHint: '提交后将附带修改意见返回蓝图，调整规格后重新启动。',
        reviseSubmit: '退回蓝图修改',
        rollback: '回滚',
        working: '正在处理…',
        rollbackHint: '合并后可用，主分支产生新提交后将锁定。',
        rollbackConfirm: '确定回滚本次合并？主分支将恢复至批准前状态。再次点击「回滚」确认，按 Esc 取消。',
        done: '已合入主分支。在主分支有新提交前可随时回滚，初始备份标签也将保留。',
        revisedDone: '已附意见退回，运行已暂停。',
        rolledBackDone: '已回滚，主分支已恢复到批准前的状态。',
        kpiTests: '完成的任务',
        kpiFiles: '改动文件',
        kpiCost: '本次总花费',
        kpiHumanInterventions: '人工介入',
        interventionDecision: '决策',
        interventionFailureAction: '失败处置',
        interventionRunControl: '运行控制',
        interventionOutcome: '返工/回滚',
        interventionPolicy: '策略修改',
        interventionScopeExtension: '放宽文件范围',
        interventionRequiredSignoffs: (count) => `另有终审签收 ${count} 次`,
        interventionNone: '全程无人值守',
        interventionExcludesNote: '不含在 Studio 外手动改文件或操作 Git',
        workspaceLocation: '项目文件夹',
        openFolder: '打开项目文件夹',
        openFile: '打开',
        revealFile: '定位目录',
        openFailed: '本地无法打开该路径，请确认文件是否仍存在。',
        deliverablesTitle: '最终交付成果',
        deliverablesEmpty: '暂未上报细分任务成果。',
        battleReportInline: '战报摘要',
        battleReportToggleShow: '展开战报',
        battleReportToggleHide: '收起战报',
        battleReportLoading: '正在加载战报……',
        battleReportFailed: '在线战报加载失败，可点击右上角「打开战报」查看。',
        copyReport: '复制战报',
        copiedReport: '已复制',
        diff: {
          title: '代码改动',
          fileCount: (count) => `${count} 个文件`,
          lineCounts: (additions, deletions) => `增加 ${additions} 行，删除 ${deletions} 行`,
          noChanges: '本轮没有代码改动。',
          unavailable: {
            legacy_run: '本次运行由旧版本发起，暂不支持在此展示代码改动。',
            no_result: '本次运行尚未生成最终结果，暂无代码改动可展示。',
            commits_missing: '仓库中未找到本次运行的提交记录，无法展示代码改动。',
          },
          loadError: '无法加载代码改动，但下方仍显示完整的改动文件列表。',
          viewLabel: '查看方式',
          viewPriority: '按优先级',
          viewTask: '按任务',
          milestoneHeading: (milestoneId, title) => `里程碑 ${planItemZh(milestoneId, title)}`,
          taskHeading: (taskId, title) => `任务 ${planItemZh(taskId, title)}`,
          milestoneFixes: '里程碑修复',
          otherChanges: '其他改动',
          reasons: {
            reviewFlaggedTask: (taskId, title) => `评审标记：任务 ${planItemZh(taskId, title)}`,
            reviewFlaggedMilestone: (milestoneId, title) => `评审标记：里程碑 ${planItemZh(milestoneId, title)}`,
            reworkedTask: (taskId, title) => `返修：任务 ${planItemZh(taskId, title)}`,
            reworkedMilestone: (milestoneId, round, title) => `返修：里程碑 ${planItemZh(milestoneId, title)}，第 ${round} 轮`,
            coreTask: (taskId, title) => `核心任务：${planItemZh(taskId, title)}`,
            docs: '文档或生成文件',
            test: '测试',
            routine: '常规改动',
          },
          binary: '二进制文件，不显示内容。',
          noHunks: '无文本内容改动（可能仅变更了文件权限）。',
          deferred: '该文件改动较多，默认折叠。',
          loadFull: '加载改动',
          loadingFull: '正在加载…',
          loadFailed: '无法加载该文件的改动。',
          retry: '重试',
          truncated: '该文件较长，仅展示前段内容。',
          lineClipped: '此行过长，已截断',
          annotateLineNew: (line) => `为改后第 ${line} 行添加批注`,
          annotateLineOld: (line) => `为改前第 ${line} 行添加批注`,
          lineAnnotated: '该行已有批注',
          rangeNew: (start, end) => `${start === end ? `第 ${start} 行` : `第 ${start}-${end} 行`}（改后）`,
          rangeOld: (start, end) => `${start === end ? `第 ${start} 行` : `第 ${start}-${end} 行`}（改前）`,
          noteLabel: '批注',
          save: '保存批注',
          cancel: '取消',
          edit: '编辑',
          remove: '删除',
          charCount: (count, limit) => `${count}/${limit} 个字符`,
          notesTitle: (count) => `逐行批注（${count}）`,
          notesHint: '点击行号添加批注，按住 Shift 点击同侧另一行号可多选。',
          notesApproveHint: '批注仅在要求修改时随意见提交，批准合入时不会附带。',
          noteOptional: '填写总体修改意见（已有批注时可选）',
          notesIncluded: (count) => `已附带 ${count} 条逐行批注，将随修改意见一同提交。`,
          storageUnavailable: '无法暂存到本机，刷新或关闭页面后未提交的批注会丢失。',
          limitCount: (limit) => `批注已达 ${limit} 条上限，请先删除一条再添加。`,
          limitText: (limit) => `一条批注最多 ${limit} 个字符。`,
          limitCompiled: (limit) => `全部批注总计超过 ${limit} 个字符，请精简后再提交。`,
        },
      },
      errors: {
        dirtyWorkingTree: '工作区有未提交改动，请先提交或暂存（git stash）后重试。',
        notReadyForFinalGate: '当前运行已不在等待终审阶段，请刷新查看最新状态。',
        rollbackRequiresCompleted: '只有在刚批准并合并后才能执行回滚。',
        rollbackMovedPastMerge: '主分支已有后续提交，无法自动回滚。',
        emptyReviseNote: '请先填写需要团队修改的内容。',
        requestTimedOut: '请求超时，未收到响应。',
      },
      route: {
        unknownRun: (shortId) => `当前工作区未找到运行 ${shortId}。`,
      },
      labLineup: {
        notice: '已套用实验室阵容（仅限本次运行）',
        waiting: '已准备来自工作流实验室的阵容，将在下一个蓝图中应用。',
        discard: '丢弃实验室阵容',
        kept: (roles) => `以下不可用角色保留了当前选择：${roles}。`,
      },
      timeMachine: {
        title: '修订历史（点选一版可回退）',
        afterRollback: '回退后本次运行会变为「已暂停」。',
        railAria: '运行谱系回退目标',
        kinds: {
          original_base: '全部修订前的原始基线',
          previous_revision: '上一版修订结果',
          pre_merge: '合并前的基准分支',
          middle: '更早的祖先修订',
          current: '当前修订',
          child: '更新的子修订',
        },
        reasons: {
          middle: '仅支持直接回退到紧邻的上一版修订或最初的原始基线。',
          current: '当前正在查看该修订。',
          newer: '该项为后续产生的新修订。',
          merged: '改动已合并，目前仅支持撤销基准分支上的合并提交。',
          not_settled: '请等待运行进入待验收或已暂停状态后再执行回退。',
          base_moved: '基准分支已有更新的提交，自动撤销合并已停用。',
          read_only: '当前运行为只读状态，不支持回退。',
          sha_missing: '该目标未记录提交哈希，无法回退。',
        },
        previewTitle: '回退预览',
        branch: '将移动的分支',
        fromSha: '当前提交',
        toSha: '恢复到提交',
        dropped: '将被丢弃',
        kept: '将被保留',
        droppedMergeOnly: '仅丢弃基准分支上的合并提交',
        keptBranchAndResult: '保留运行分支及其结果提交',
        keptParentChain: '保留上一版修订结果及更早提交',
        keptBaseCommit: '保留最初的原始基线提交',
        rfcTitle: '蓝图快照对比',
        currentRfc: '当前修订蓝图',
        targetRfc: '目标修订蓝图',
        rfcLoading: '正在加载已保存的蓝图快照...',
        rfcIdentical: '两版修订保存的蓝图内容完全相同。',
        rfcMissing: '未找到该运行保存的蓝图快照。',
        rfcNoneForBase: '原始基线早于当前运行链，无对应蓝图快照。',
        rfcSameRevision: '撤销合并仍处于同一版修订，蓝图无变化。',
        rfcError: '无法读取蓝图快照。',
        rfcTruncated: '快照超出预览上限，已截断显示。',
        onlyInCurrent: '仅当前修订包含的行',
        onlyInTarget: '仅目标修订包含的行',
      },
      inbox: {
        label: '决策收件箱',
        buttonAria: (count) => (count > 0 ? `决策收件箱（${count} 项待处理）` : '决策收件箱（空）'),
        empty: '当前无待处理运行。',
        windowNote: (window) => `只检查最近 ${window} 次运行`,
        kinds: {
          waiting_human: '待人工决策',
          ready_for_final_gate: '待最终验收',
          failed: '运行失败',
          paused: '运行已暂停',
          long_cooldown: '配额冷却中',
        },
        targetTask: (taskId) => `任务 ${taskId}`,
        targetMilestone: (milestoneId) => `里程碑 ${milestoneId}`,
        targetSignOff: '最终验收',
        targetRun: '整次运行',
        archive: '归档',
        unarchive: '取消归档',
        archived: '已归档',
        archivedToast: '已归档',
        unarchivedToast: '已取消归档',
        archiveAria: (runId) => `归档运行 ${runId}`,
      },
      briefing: {
        title: '离开期间',
        markAria: '离开期间有新动态',
        entryLabel: '查看离开期间动态',
        loading: '正在加载动态…',
        noCursor: '暂无离开记录。切走或关闭 Studio 后再次返回，将在此汇总期间动态。',
        empty: '此后无新事件。',
        since: (when) => `自 ${when} 起`,
        runSince: (when) => `本次运行已读至 ${when}，仅显示此后的事件`,
        markAll: '全部标为已读',
        markRun: '标为已读',
        openBuild: '在施工中打开',
        openSignOff: '在验收中打开',
        eventCount: (count) => `${count} 个事件`,
        range: (first, last) => `从 ${first} 到 ${last}`,
        humanInterventions: (count) => `人工介入 ${count} 次`,
        counts: {
          run_completed: '运行完成',
          run_failed: '运行失败',
          run_paused: '运行暂停',
          run_resumed: '运行恢复',
          milestones_passed: '里程碑通过',
          milestones_rejected: '里程碑退回',
          tasks_passed: '任务通过',
          tasks_failed: '任务失败',
          tasks_escalated: '任务升级',
          gate_passed: '门禁回执通过',
          gate_failed: '门禁回执失败',
          decisions_resolved: '人工决策已处理',
          diagnoses: '失败诊断',
          failure_actions: '手动失败重试',
          failure_actions_auto: '自动失败重试',
          diagnosis_activity: '其他诊断记录',
          plan_lint_warnings: '计划体检警告',
          other: '其他事件',
        },
        notableTitle: '重点事件',
        notableNone: '暂无重点事件',
        notableMore: (shown, total) => `显示 ${shown} 条，共 ${total} 条重点事件`,
        exitCode: (code) => `退出码 ${code}`,
        couldNotRun: (reason) => `无法运行：${reason}`,
        waitingTitle: '当前等待事项',
      },
      swimlanes: {
        aria: '模型接力泳道',
        unknownModel: '未知模型',
        openEnded: '未记录结束时间',
        duration: (sec) => `耗时：${sec}`,
        callsSummary: (calls, models) => `共 ${models} 条模型泳道、${calls} 次调用`,
      },
      liveOutput: {
        title: '实时输出',
        regionAria: '模型调用的实时输出',
        raw: '原始输出',
        backToLatest: '回到最新',
        noCall: '暂无模型调用。',
        unavailable: '本次调用无实时输出。',
        waiting: '运行中，暂无输出（部分工具仅在结束时输出）',
        receiving: '已收到模型事件，正在等待正文或工具调用。',
        ended: '本次调用已结束。',
        capped: '输出过长，后续内容已截断',
        earlierOmitted: '较早的输出已省略。',
      },
      blockedScope: (inMilestone, laterMilestones, laterTasks) => {
        const here = inMilestone > 0 ? `阻塞本里程碑 ${inMilestone} 个任务` : '';
        const later = [laterMilestones > 0 ? `${laterMilestones} 个里程碑` : '', laterTasks > 0 ? `${laterTasks} 个任务` : '']
          .filter(Boolean).join('、');
        return [here, later ? `后续还有 ${later}等待执行` : ''].filter(Boolean).join('，');
      },
      quota: {
        sectionTitle: '供应方配额',
        pillReset: (provider, clock) => `${provider} ${clock} 重置`,
        pillCooldown: (provider, remaining) => `${provider} 冷却剩余 ${remaining}`,
        pillBilling: (provider) => `${provider} 额度耗尽`,
        drawerWaitingReset: (provider, remaining, clock) =>
          `${provider} 冷却中，剩余 ${remaining}（预计 ${clock} 重置，也可在上方换模型继续）`,
        drawerCooldown: (provider, remaining) => `${provider} 限流冷却中，剩余 ${remaining} 后自动重试。`,
        drawerBilling: (provider) => `${provider} 余额或月度硬上限已耗尽，请充值或改派其他供应方。`,
      },
      remoteAccess: {
        groupTitle: '远程与手机访问',
        groupNote: '通过 Tailscale、HTTPS 隧道或经确认的局域网在手机端配对使用 Studio。',
        enableLabel: '开启远程访问认证',
        enableDesc: '开启后，外部设备需扫码配对才能访问，当前浏览器保持登录。',
        enableHintDesktop: '开启后，这台电脑上的其他浏览器需要通过 VibeBaton Studio 启动器重新打开 Studio。',
        loopbackBindNote: (port) =>
          `当前仅监听本机 127.0.0.1:${port}（走本机隧道无需重启）。若需 Tailscale 或局域网直连，请改用 baton ui --host 0.0.0.0 --port ${port} 启动。`,
        plaintextLanLabel: '允许局域网明文 HTTP 访问',
        plaintextLanWarning: '局域网明文 HTTP 存在配对码与会话泄露风险，建议优先使用 Tailscale 或 HTTPS 隧道。',
        remoteFinalizeLabel: '允许手机端批准终审合入 main',
        remoteFinalizeWarning: '默认关闭。关闭后，手机端仅可查看进度、处理卡点、换模型重试或提修改意见，不能直接合入。',
        urlLabel: '二维码访问地址',
        urlPlaceholder: '示例：https://studio.example.com',
        generateQr: '生成手机配对二维码',
        generatingQr: '正在生成二维码…',
        qrTitle: '使用手机扫码配对',
        qrExpires: (remaining) => `一次性配对码将在 ${remaining} 后失效`,
        qrExpired: '配对码已过期，请重新生成。',
        manualCodeLabel: '一次性配对码',
        copyLink: '复制配对链接',
        copiedLink: '已复制',
        devicesTitle: (count) => `已配对设备（${count} 台）`,
        noDevices: '暂无已配对的远程设备。',
        desktopSessionTag: '这台电脑',
        currentSessionTag: '当前',
        revokeAll: '全部吊销下线',
        revokeAllHint: '「全部吊销下线」只会吊销手机会话。',
        revokeOne: '移除',
        cannotRevokeCurrent: '这是当前窗口正在使用的会话，不能在这里移除。',
        desktopOnlyNote: '远程访问设置仅限在本机桌面端修改。',
        loginTitle: '手机端扫码配对',
        loginSubtitle: '请输入桌面端「设置 → 本机数据」中显示的一次性 12 位配对码。',
        desktopUseHereTitle: '在这台电脑上使用',
        desktopUseHereBody: '请从 VibeBaton Studio 启动器重新打开 Studio，或在终端运行 baton open。',
        desktopCodeExpired: '口令已失效，请重新打开 Studio。',
        plaintextBlocked: '局域网明文 HTTP 访问已禁用。请改用 Tailscale / HTTPS 隧道，或在桌面端设置中勾选允许明文局域网。',
        codeLabel: '一次性配对码',
        codePlaceholder: '输入配对码，如 XXXX-XXXX-XXXX',
        loginButton: '解锁 Studio',
        pairingInProgress: '正在验证配对码…',
        invalidCode: '配对码无效或已过期，请在桌面端重新生成。',
        rateLimited: (seconds) => `尝试失败次数过多，请等待 ${seconds} 秒后再试。`,
        mobileStatusTitle: '运行状态',
        mobileInboxTitle: '待办决策与恢复',
        mobileProgressTitle: '实时进展',
        mobileSignOffTitle: '终审签收',
        mobileOutputHeading: '最新模型实时输出',
        mobileEventsHeading: '关键时间线事件',
        mobileNoOutput: '当前暂无运行中输出。',
        mobileDiffHeading: (count) => `改动文件（共 ${count} 个，按风险排序）`,
        mobileShowDiff: '展开改动',
        mobileHideDiff: '收起',
        mobileDiffUnavailable: '当前运行暂不支持查看代码差异。',
        mobileRemoteFinalizeDisabled: '未开启手机端合入权限。可先提交修改意见，或返回桌面端批准合并。',
        mobileSignOut: '锁定退出',
        mobileDecisionNote: '附言（可选）',
        mobileRetryNote: '重试提示（可选）',
        mobileModelLabel: '改用模型重跑',
        mobileRetryButton: '重新运行',
        mobileApproveMerge: '批准并在后台合入',
        mobileReviseButton: '要求修改',
        mobileRevisePlaceholder: '填写需要调整的问题…',
        mobileNoActiveRun: '当前未选中运行，请在顶部选择历史运行或在桌面端启动。',
        mobileDesktopSettings: '设置',
      },
    },
    lab: {
      banner: '实验室：用于设计与推演工作流，不会实际执行或改动项目文件。',
      launchWithLineup: '使用该阵容创建蓝图',
    },
    projectDefaults: {
      title: '项目默认配置',
      scope: '项目默认',
      description: '以下修改将写入当前仓库的 .baton/baton.toml，作为后续运行的默认配置。',
      budget: '预算档位',
      rolesTitle: '角色默认配置',
      provider: '提供方',
      channel: '渠道',
      model: '模型',
      effort: '思考强度',
      customModelOption: '自定义模型…',
      customModelInput: '自定义模型名',
      effortDefault: '模型默认',
      rolesNote: '各角色默认按此配置运行。若任务有单独指定或受预算档位影响，会自动按需调整模型与思考强度。',
      policyHelp: '配置运行中需暂停等待人工批准的关卡。',
      customModelTag: '自定义',
      save: '保存角色配置',
      saving: '保存中…',
      loadFailed: '无法加载项目默认配置。',
      worktreePresets: {
        title: '任务工作树预置',
        note: '配置任务工作树自动共享的依赖目录与复制的测试文件（写入 [worktree]）。',
        sharedDirsLabel: '共享依赖目录',
        sharedDirsHelp: '每行填一个相对路径（如 .venv、web/node_modules），以目录联接挂载进工作树，不重复拷贝。',
        copyFilesLabel: '复制测试配置文件',
        copyFilesHelp: '每行填一个相对路径（如 .env.test），未改动时不会污染 git 状态或被提交进分支。',
        copyFilesSecurityNote: '任务模型可读取所列文件，切勿放入生产密钥。',
        candidatesLabel: '工作区自动探测到：',
        applyRecommended: '应用推荐预置',
        applySuccess: '已保存推荐的工作树预置。',
        editableVenvWarning: (dirs) => `${dirs} 包含指向主仓库的可编辑安装。系统已优先加载工作树路径，确保门禁测试的是工作树代码。`,
        missingPathsWarning: (paths) => `当前工作区未找到以下配置路径：${paths}`,
        legacyFallbackNote: '尚未自定义 [worktree] 配置，当前默认共享 web/node_modules。',
        save: '保存工作树预置',
        saving: '保存中…',
        saved: '工作树预置已保存。',
        loadFailed: '无法加载工作树预置配置。',
      },
    },
    glossary: {
      open: '术语表',
      title: '术语表',
      all: '全部',
      close: '关闭',
      search: '搜索术语…',
      plain: '通俗解读',
      pro: '技术定义',
      related: '相关术语',
      gotIt: '已知晓，不再标出',
      empty: '无匹配术语。',
    },
  },
};
