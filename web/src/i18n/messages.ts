import type { DecisionKind } from '../api/client';
import type { CrossReviewIneligibleReason } from '../components/guided/crossReview';
import type { TourStepId } from '../components/tour/tourSteps';
import type { PlanLintCheck } from '../engine/planLint';
import type { ReasonCode } from '../lib/locationLanding';
import type { ApprovalGate, ApprovalPreset } from '../policy/approvalPolicy';
import type { AttentionCategory, BudgetProfile, CostTier, ExecutionState, NodeType, PresetCategory, Scenario, TraceKind } from '../types/graph';

export type Locale = 'en' | 'zh';

function textFor(locale: Locale) {
  return (en: string, zh: string) => locale === 'en' ? en : zh;
}

function launchMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    title: text('Ready to build', '准备开始施工'),
    upgrades: {
      title: text('Newer models available', '有更新的型号'),
      unverified: text('Not verified on this device', '未经本机验证'),
      effort: text('Thinking effort', '思考强度'),
      samePrice: text('Price unchanged', '价格不变'),
      noPrice: text('Price unavailable', '暂无价格'),
      rates: text('Input / output / cached input (USD per million tokens)', '输入 / 输出 / 缓存输入（美元每百万词元）'),
      all: text('Replace all', '全部更换'),
      choose: text('Choose individually', '逐个选择'),
      apply: text('Replace selected models', '更换选中型号'),
      skip: text('Skip this time', '这次不换'),
      dismiss: text('Do not remind me again', '不再提醒'),
      queryFailed: text('Could not check for newer models. You can still start.', '查询新型号失败，仍可开始施工。'),
      dismissFailed: text('Could not save your reminder preference.', '保存提醒偏好失败。'),
      projectFailed: text('Could not update project models.', '更新项目型号失败。'),
      projectSkipped: text('Project models skipped', '已跳过项目型号'),
      sceneFailed: text('Could not save scenes. Earlier project changes are still in effect.', '场景保存失败，已写入的项目更改仍然生效。'),
      scopeRunOnly: text('This run only', '仅本次运行'),
      scopeProjectRole: text('Project role', '项目角色'),
      scopeProjectFallback: text('Project fallback', '项目备用'),
      scopeDeviceScene: text('Device scenes', '本机场景'),
      saveHint: text('Only checked project or device items are saved; run-only items stay in this run.', '仅勾选的项目或本机项会保存，仅本次运行项不写入磁盘。'),
      statusApplied: text('Applied', '已应用'),
      statusPending: text('Pending', '待应用'),
      statusFailed: text('Failed', '失败'),
      conflict: text('Upgrade preview changed. Refresh before applying.', '升级预览已变化，请刷新后再应用。'),
      refresh: text('Refresh preview', '刷新预览'),
    },
    action: text('Review and start', '核对并启动'),
    launching: text('Starting build...', '正在开始施工……'),
    retry: text('Retry start', '重试启动'),
    confirm: text('Confirm and start', '确认并启动'),
    blocked: text('Complete the blueprint and select a ready team before starting.', '请先完成蓝图并选择已就绪的阵容。'),
    uncertain: text('The start result is unknown. Retry with the same request to check.', '启动状态未确认，请重试同一请求。'),
    preflightFailed: text(
      'Launch checks failed. Review the team and settings before confirming again.',
      '施工前检查未通过，请核对阵容和设置后重新确认。',
    ),
    notReadyTitle: text('Some roles cannot start', '部分角色无法启动'),
    notReady: {
      notInstalled: (tool: string, role: string) => text(
        `${tool} for ${role} is not installed`,
        `${role} 的 ${tool} 未安装`,
      ),
      notAuthenticated: (tool: string, role: string, command: string) => text(
        `${tool} for ${role} is not signed in. Run \`${command}\` in a terminal.`,
        `${role} 的 ${tool} 未登录：在终端运行 \`${command}\``,
      ),
      notAuthenticatedPrompt: (tool: string, role: string, command: string) => text(
        `${tool} for ${role} is not signed in. Run \`${command}\` and follow the prompts to sign in.`,
        `${role} 的 ${tool} 未登录：运行 \`${command}\` 并按提示登录`,
      ),
      missingKey: (tool: string, role: string, key: string) => text(
        `${tool} for ${role} is missing an API key. Check ${key}.`,
        `${role} 的 ${tool} 缺少密钥：检查 ${key}`,
      ),
      unknown: (tool: string, role: string) => text(
        `${tool} for ${role} is unavailable. Run \`baton doctor\` to check.`,
        `${role} 的 ${tool} 不可用，请运行 \`baton doctor\` 检查`,
      ),
    },
    fallbackTitle: text('Using fallback models', '已使用备用模型'),
    fallbackOnly: (role: string, provider: string, fallback: string) => text(
      `${role} is using fallback ${fallback} because ${provider} is not ready.`,
      `${role} 的主工具 ${provider} 未就绪，本次运行改用备用 ${fallback}。`,
    ),
    activeRun: text('A build is already active.', '已有施工正在进行。'),
    flowLean: text(
      'Lean flow: one model builds it and another reviews it, with no separate planning step. The checks and your final sign-off still run.',
      '精简流程：跳过规划，直接施工与审查，测试和验收照常。',
    ),
    flowFull: text('Full flow: the work is planned first, then built and reviewed.', '完整流程：先做规划，再施工和审查。'),
    flowFullSmall: text(
      'Full flow: the work is planned first. Small projects are split into fewer tasks and skip the per-task review; the tests and the final check still run.',
      '完整流程：先规划再施工。小项目精简拆解并省去逐项评审，测试与最终验收照常。',
    ),
    flowWhy: {
      size_not_small: text('The lean flow is only for small projects.', '精简流程仅适用于小型项目。'),
      panel_mode: text('The lean flow is not used while the specialist panel is on.', '开启专家小组时不可使用精简流程。'),
      no_verification_command: text(
        'The lean flow needs a check command in the document that can run as written.',
        '精简流程要求文档包含可执行的检查命令。',
      ),
      lean_flow_off: text('You turned the lean flow off for this run.', '本次运行已关闭精简流程。'),
    },
    flowChecking: text('Checking which flow this run will use...', '正在确定运行流程…'),
    flowInherited: text('A revision keeps the flow setting of the previous run.', '修订沿用上一次运行的流程设置。'),
    leanSwitch: text('Use the lean flow', '使用精简流程'),
    pauseAfterPlan: text('Pause after planning', '规划完成后暂停'),
    pauseAfterPlanHint: text(
      'The run pauses once the plan is ready so you can change task and milestone models, then confirm to start building.',
      '规划完成后暂停，以便调整各任务模型后再开始施工。',
    ),
    thisRunOnly: text('This run only', '仅本次运行'),
    projectDefault: text('Project default', '项目默认'),
    approvalPolicy: text('Approval policy', '审批策略'),
    confirmTitle: text('Check what this run will use', '确认运行配置'),
    confirmDocument: text('Document', '文档'),
    untitled: text('Untitled document', '未命名文档'),
    confirmTeam: text('Team', '阵容'),
    confirmMode: text('How it runs', '执行方式'),
    modePanel: text('Specialist panel first, then automatic build', '先专家小组，再自动施工'),
    confirmFlow: text('Flow', '流程'),
    confirmBudget: text('Budget profile', '预算档位'),
    budgetLoading: text('Loading...', '正在读取……'),
    budgetUnavailable: text('Could not read the project budget.', '无法读取项目预算。'),
    changeBudget: text('Change in Run policy', '去「运行策略」修改'),
    lineupByBudget: (budget: string) => text(`Lineup recommended for "${budget}" budget`, `阵容按「${budget}」档推荐`),
    lineupCustomBudget: text('Custom lineup - does not change with the budget profile', '手动调整的阵容，不随预算档位变化'),
    missingSections: text(
      'The document is missing these sections: {sections}. You can still start the build.',
      '文档缺少以下章节：{sections}。仍可开始施工。',
    ),
    back: text('Back', '返回'),
    bindingsTitle: text('Acceptance checks', '验收检查绑定'),
    bindingsNote: text(
      'Confirm which check commands verify each numbered criterion; clear a row to check it yourself.',
      '指定每条验收条件对应的检查命令，留空则改为人工核查。',
    ),
    bindingsLoading: text('The architect model is matching check commands to the criteria...', '架构模型正在为验收条件匹配检查命令…'),
    bindingsUnavailable: text(
      'No suggestion came back. You can still start, or tick the commands yourself.',
      '未能获取自动建议，可直接启动或手动勾选命令。',
    ),
    bindingsNone: text('The document has no numbered acceptance criteria or runnable check commands.', '文档中无编号验收条件或可执行检查命令。'),
    bindingsClear: text('Clear', '清空'),
    bindingsNoBinding: text('No binding, checked by a person', '无绑定，由人工核查'),
    defaultLineupNotice: text('This project has no config of its own yet, so the default lineup is used', '当前项目尚未配置独立阵容，将使用默认阵容'),
    defaultLineupOpenConfig: text('Open Roles and lineups', '去「角色与阵容」'),
  };
}

function workspaceMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    readiness: {
      ready: text('Ready', '已就绪'),
      partial: text('Partly ready', '部分可用'),
      cooldown: text('Provider cooling down', '服务商冷却中'),
      pendingCount: text('Pending: {count}', '待处理 {count} 项'),
      /** On the readiness pill, which sits beside the decision inbox and its own count. */
      blocked: text('Cannot build yet', '暂不可施工'),
      checking: text('Checking...', '正在检查…'),
      checkingHint: text('Checking your project folder and coding tools...', '正在检查项目文件夹和编程工具…'),
      refresh: text('Check again', '重新检查'),
      panelTitle: text('Workspace & tools', '工作区与工具'),
      hide: text('Hide', '收起'),
      done: text('Done', '完成'),
      noGit: text('Version history is off for this folder', '当前文件夹还没开启版本记录'),
      noCommits: text('This project has no first save point yet', '当前仓库尚无初始提交'),
      noTeam: text('No coding tool is ready', '暂无就绪的编程工具'),
      toolsUnavailable: text('Not ready: {tools}', '未就绪：{tools}'),
      checkFailed: text('The folder and tools could not be checked', '无法检查文件夹和工具'),
      launchBlocked: text('The build cannot start yet: {reason}', '暂无法开始施工：{reason}'),
      openSetup: text('Open workspace & tools', '打开工作区与工具'),
    },
    folder: {
      pickFolder: text('Choose project folder', '选择项目文件夹'),
      applyPath: text('Open', '打开'),
      resetPath: text('Reset', '恢复默认'),
      pathPlaceholder: text('Or paste a folder path and press Enter', '或粘贴文件夹路径，按回车打开'),
      currentFolder: text('Current project folder', '当前项目文件夹'),
      browsing: text('Opening folder picker...', '正在打开文件夹选择窗口……'),
      switchingFolder: text('Switching project folder and scanning tools...', '正在切换项目文件夹并扫描工具……'),
      initializingGit: text('Turning on version history...', '正在开启版本记录……'),
      gitReady: text('Version history is on. Every change can be reviewed and undone.', '版本记录已开启，每一处改动都可审阅、可撤销。'),
      gitMissing: text(
        'This folder does not track version history yet. Turn it on so every change can be undone.',
        '当前文件夹尚未开启版本记录。开启后，每处改动均可审阅与撤销。',
      ),
      initGit: text('Turn on version history', '开启版本记录'),
      firstCommitMissing: text(
        'This project has no first save point yet, and the build starts from one. The button below creates an empty first save point; your files are not added or changed.',
        '项目尚无初始提交，需先创建一个空提交作为起点（不会改动现有文件）。',
      ),
      createFirstCommit: text('Create first save point', '创建初始存档'),
      creatingFirstCommit: text('Creating the first save point...', '正在创建初始存档…'),
      firstCommitDone: text('First save point created.', '初始存档已创建。'),
      continueNeedsHistory: text(
        'Finish setting up version history above first; the build needs it to start.',
        '先完成上方的版本记录准备，才能开始施工。',
      ),
    },
    feedback: {
      folderSelected: text('Project folder updated.', '项目文件夹已切换。'),
      gitEnabledDone: text('Version history turned on.', '版本记录已开启。'),
    },
  };
}

const WORKSPACE_EN = workspaceMessages('en');
const WORKSPACE_ZH = workspaceMessages('zh');

function signOffDetailMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    title: text('Review and sign off', '检查并验收'),
    baseBranch: text('Base branch', '基准分支'),
    baseSha: text('Base at launch', '启动时基准提交'),
    startSha: text('Run start', '本次起始提交'),
    resultSha: text('Run result', '本次结果提交'),
    currentBaseSha: text('Current base', '当前基准提交'),
    mergedSha: text('Merged commit', '合并提交'),
    parentRun: text('Previous run', '上一次运行'),
    currentRun: text('Current run', '当前运行'),
    approve: text('Approve & merge', '验收并合并'),
    merging: text('Merging...', '正在合并……'),
    merged: text('Changes merged.', '改动已合并。'),
    reintegrated: text('Changes were integrated with the updated base and merged.', '改动已与更新后的基准整合，并已合并。'),
    gateFailed: text('Not merged. The base branch was not updated.', '未执行合并，基准分支保持不变。'),
    conflict: text('Changes conflict with the current base.', '改动与当前基准存在冲突。'),
    background: {
      progressLabel: text('Approval progress', '批准进度'),
      integrating: text('Integrating the result with the latest base...', '正在将结果集成至最新基准分支…'),
      gating: (index: number, total: number) => text(
        `Running check ${index} of ${total} on the integrated result`,
        `正在执行集成后检查（${index}/${total}）`,
      ),
      keepWorktree: text('Do not change the local workspace until the approval finishes.', '批准完成前，请不要修改本地工作区。'),
      progressUnavailable: text('Cannot read the approval progress right now. Retrying...', '暂时无法读取批准进度，正在重试…'),
      interrupted: text(
        'The last approval stopped before it finished (Studio may have restarted). The base may already include this result; check it before approving again.',
        '上次合并意外中断，基准分支可能已包含部分改动，请核对后再重新批准。',
      ),
      failedAt: (time: string) => text(`The last approval, started ${time}, did not finish:`, `上次批准（${time} 发起）未完成：`),
      couldNotRun: (reason: string) => text(`could not run: ${reason}`, `无法运行：${reason}`),
    },
    changedFiles: text('Changed files', '改动文件'),
    verification: text('Verification result', '验证结果'),
    verificationPassed: text('Passed', '通过'),
    baselineMissing: text('Not recorded', '未记录基准提交'),
    actionFailed: text('Could not complete the action. The original error is available below.', '操作未能完成，可展开查看错误原文。'),
    revertGuidance: text(
      'Run the command below in a terminal to revert only this merge and keep later commits; replace <merge-commit> with the Merged commit shown above.',
      '可在终端运行以下命令撤销本次合并（保留后续提交），注意将 <merge-commit> 替换为上方的合并提交。',
    ),
    verificationFailed: text('Failed', '失败'),
    noGates: text('No gate records', '无门禁记录'),
    verificationNotReturned: text('Not returned', '未返回'),
    verificationNotReturnedHint: text('The response did not include check results.', '响应未返回检查结果。'),
    outcome: {
      title: text('What was completed and what remains', '本次完成与未完成'),
      completed: text('Completed', '已完成'),
      incomplete: text('Incomplete or needs checking', '未完成（待确认）'),
      itemCount: (n: number) => text(String(n), n + ' 项'),
      expand: (n: number) => text('Show all (' + n + ' items)', '展开全部（共 ' + n + ' 项）'),
      collapse: text('Show fewer', '收起'),
      originals: text('Original records', '查看原始记录'),
      noCompleted: text('No completed items recorded.', '暂未记录已完成事项。'),
      noIncomplete: text('No unfinished items recorded.', '暂未记录未完成事项。'),
      evidencePending: text('Acceptance checks are still being read.', '正在读取验收检查记录。'),
      translating: (count: number) => text(
        `Translating ${count} ${count === 1 ? 'item' : 'items'} written in Chinese.`,
        `正在翻译 ${count} 条英文记录。`,
      ),
      translationUnavailable: text(
        'Translation is not available right now, so some items are shown as written.',
        '暂时无法翻译，部分条目显示英文原文。',
      ),
      evidenceUnavailable: text('Acceptance check records are unavailable.', '目前无法读取验收检查记录。'),
      untitled: text('Untitled task', '未命名任务'),
      files: text('Related files', '相关文件'),
      commands: text('Verification commands', '验证命令'),
      automatedCheck: text('the automated check', '自动检查'),
      fileCount: (count: number) => text(count === 1 ? '1 file changed' : count + ' files changed', '改动 ' + count + ' 个文件'),
      direct: (done: number, pending: number) => text(
        done + ' complete, ' + pending + ' to finish or check.',
        '已完成 ' + done + ' 项，另有 ' + pending + ' 项待完成或核对。',
      ),
      friendly: (pending: number): string => text(
        pending ? 'Start with the items still to finish or check.' : 'Review the results below when you are ready.',
        pending ? '建议优先查看待完成或待核对事项。' : '可查看下方记录了解本次交付详情。',
      ),
      strict: text('Acceptance items require a recorded passing check.', '验收条件以有记录的通过结果为准。'),
      running: text('The run is in progress.', '本次运行正在进行。'),
      ready: text('The run is ready for sign-off.', '本次运行等待最终验收。'),
      paused: text('The run is paused.', '本次运行已暂停。'),
      waiting: text('The run is waiting for your input.', '本次运行等待人工处理。'),
      stopped: text('The run stopped after a failure.', '本次运行遇到问题后停止。'),
      superseded: text('A newer run took over.', '后续运行已接替本次运行。'),
      merged: text('The run is complete.', '本次运行已结束。'),
      taskFailed: text('The task failed', '任务执行失败'),
      taskPending: text('Still to do', '尚未完成'),
      taskRunning: text('Still running', '仍在执行'),
      taskWaiting: text('Waiting for input', '等待人工处理'),
      taskSkipped: text('Skipped', '本次跳过'),
      checkFailed: text('The check failed', '检查未通过'),
      checkEnvironmentError: text('Checks could not run', '检查无法运行'),
      filesOnly: text('Related files changed. An automated check still needs to run.', '已修改相关文件，尚未运行自动检查命令。'),
      boundNotRun: text('The selected check has yet to run.', '已绑定的检查命令尚未运行。'),
      unlinked: text('Still needs a check or manual review.', '还需要检查命令或人工核对。'),
    },
    dirtyWorktree: {
      title: text('Uncommitted changes in the project, nothing was merged', '工作区存在未提交改动，已中止合并'),
      explain: text(
        'Merging updates files in the project folder and could overwrite these changes, so nothing was touched. Stash them and merge (restore with one click afterwards), or commit or stash them yourself and click Approve & merge again.',
        '工作区有未提交改动，为避免覆盖已中止合并。可先暂存并合并（事后可一键恢复），或手动处理后重试。',
      ),
      modifiedTag: text('Modified', '已修改'),
      untrackedTag: text('New file', '新文件'),
      batonConfigTag: text('VibeBaton config', 'VibeBaton 配置'),
      moreFiles: (count: number) => text(`and ${count} more file(s)`, `以及另外 ${count} 个文件`),
      showAll: text('Show all files', '展开全部文件'),
      stashAndMerge: text('Stash local changes & merge', '暂存本地改动并继续合并'),
      stashHint: text(
        'Your local edits will be safely tucked away (not deleted), and you can restore them with one click after merging.',
        '本地改动将暂存至 Git Stash，合并后可一键恢复。',
      ),
      manualCommandLabel: text('Or run in your terminal:', '或在终端手动运行：'),
      copyCommand: text('Copy command', '复制命令'),
      copied: text('Copied', '已复制'),
      stashedNotice: (count: number) => text(
        `Your ${count} local file(s) were safely stashed before merging and were not lost.`,
        `合并前已暂存 ${count} 个本地文件。`,
      ),
      restoreStash: text('Restore stashed changes', '恢复暂存改动'),
      restoringStash: text('Restoring...', '正在恢复…'),
      stashRestored: text('Your stashed local changes have been restored to the workspace.', '已将暂存的本地改动恢复至工作区。'),
      stashConflict: text(
        'Some restored files conflicted with the merged code. Your stash is still preserved in Git; check these files:',
        '恢复暂存时部分文件与合并代码冲突，暂存记录仍保留在 Git 中，请检查以下文件：',
      ),
      stashNotFound: text('The saved stash entry was already restored or removed.', '该暂存记录已被恢复或清理。'),
    },
  };
}

function diagnosisMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    title: text('Failure diagnosis', '失败诊断'),
    failedTask: text('Failed task', '失败任务'),
    moreTasks: (count: number) => text(`Plus ${count} more`, `另有 ${count} 个`),
    attempts: text('Attempts', '尝试次数'),
    modelTime: text('Model time', '模型用时'),
    lastExitCode: text('Last gate exit code', '最后门禁退出码'),
    notRecorded: text('Not recorded', '未记录'),
    loading: text('Reading the diagnosis...', '正在读取诊断……'),
    loadFailed: text('The diagnosis could not be read.', '无法读取诊断。'),
    none: text('No diagnosis yet.', '尚未诊断。'),
    running: text('A model is diagnosing this failure. The result appears here when it is ready.', '正在诊断失败原因…'),
    starting: text('Starting the diagnosis...', '正在发起诊断……'),
    failedStatus: text('The diagnosis did not finish.', '诊断未完成。'),
    skipped: text('The failure was not diagnosed.', '本次失败未执行诊断。'),
    superseded: text('This diagnosis belongs to an earlier failure and is kept for reading only.', '该诊断属于较早的失败记录，仅供查看。'),
    reasons: {
      read_only_violation: text('The model tried to change files, so its result was discarded.', '模型试图修改文件，结果已作废。'),
      isolation_error: text('A read-only copy of the repository could not be prepared.', '无法准备仓库的只读副本。'),
      provider_error: text('The model call failed.', '模型调用失败。'),
      invalid_output: text('The model reply could not be read.', '无法读取模型的回复。'),
      interrupted: text('The diagnosis stopped before it reported back.', '诊断在返回结果前中断。'),
      limit_reached: text('The run has reached its usage limit.', '运行已达到用量上限。'),
      disabled: text('Automatic diagnosis is off for this project.', '本项目关闭了自动诊断。'),
      no_read_only_target: text('No configured model can run read-only.', '当前配置的模型均不支持只读模式。'),
    },
    categories: {
      transient: text('Likely transient', '疑似偶发'),
      deterministic: text('Repeats every time', '稳定复现'),
      undetermined: text('Cause unclear', '原因不明'),
    },
    caveat: text('Model analysis, may be wrong', '模型分析，可能有误'),
    analysisBy: (model: string) => text(`Analysis by ${model}`, `分析模型：${model}`),
    diagnose: text('Ask a model to diagnose', '发起模型诊断'),
    rediagnose: text('Diagnose again', '重新诊断'),
    viewFull: text('View full diagnosis and ask', '查看完整诊断与追问'),
    retryWithNote: text('Retry with a note', '带说明重试'),
    retryWithScope: (count: number) => text(
      count === 1
        ? 'Add 1 file to the allowed paths and retry'
        : `Add ${count} files to the allowed paths and retry`,
      `将 ${count} 个文件加入白名单并重试`,
    ),
    retryWithTimeout: (seconds: number) => text(
      `Extend the gate timeout to ${seconds} seconds and retry`,
      `将门禁超时延长至 ${seconds} 秒并重试`,
    ),
    confirm: {
      title: text('Confirm before retrying', '重试前确认'),
      task: text('Task', '任务'),
      addPaths: text('Files added to the allowed paths', '加入白名单的文件'),
      timeout: text('New gate timeout', '新的门禁超时'),
      timeoutValue: (from: number, to: number) => text(
        `From ${from} to ${to} seconds per gate run`,
        `每次门禁最长从 ${from} 秒延长到 ${to} 秒`,
      ),
      note: text('Note passed to the executor', '附给执行模型的说明'),
      noteFromDiagnosis: text('Written by the diagnosis and forwarded by you.', '由诊断生成，经确认后附加。'),
      noteFromYou: text('Written by you.', '人工撰写。'),
      noNote: text('No note is added.', '不附加说明。'),
      recorded: text(
        'This is recorded in the run history. The gate runs again before the task can pass.',
        '本次操作将记入历史，重试后会重新执行门禁检查。',
      ),
      submit: text('Confirm and retry', '确认并重试'),
      cancel: text('Cancel', '取消'),
      working: text('Retrying...', '正在重试…'),
    },
    dialog: {
      title: (shortId: string) => text(`Failure diagnosis for run ${shortId}`, `运行 ${shortId} 的失败诊断`),
      factsTitle: text('Run record (logged facts, not model output)', '运行记录（系统记录，非模型推断）'),
      analysisTitle: text('Model analysis', '模型分析'),
      chatTitle: text('Follow-up questions', '追问'),
      modelChoice: text('Diagnosis model', '诊断模型'),
      readOnly: text(
        'Follow-up questions are read-only and never change the repository. To retry or adjust, close this dialog and confirm in the failed-run card.',
        '追问为只读模式，不会改动仓库。如需重试或调整，请关闭弹窗后在外层确认。',
      ),
      avoidsFailedModel: text('The diagnosis model differs from the executor that failed', '诊断模型与失败时的执行模型不同'),
      sameAsFailedModel: text(
        'The diagnosis model is the executor that failed and may share its blind spots',
        '诊断模型与失败执行模型相同，可能存在相同盲点',
      ),
      rediagnose: text('Diagnose again with the selected model', '用所选模型重新诊断'),
      noReport: text('No report yet.', '暂无诊断报告。'),
      question: text('Your question', '追问内容'),
      send: text('Send', '发送'),
      sending: text('Sending...', '正在发送……'),
      chatUnavailable: text('Questions open once the current diagnosis is complete.', '当前诊断完成后才能追问。'),
      modelLabel: text('Model', '模型'),
    },
    facts: {
      status: text('Run status', '运行状态'),
      mode: text('Mode', '模式'),
      startedAt: text('Started', '开始时间'),
      finishedAt: text('Finished', '结束时间'),
      earlierRetries: text('Earlier retries', '此前重试次数'),
      task: text('Task', '任务'),
      exitCodes: text('Gate exit codes', '门禁退出码'),
      verifyCmd: text('Verification command', '验证命令'),
      allowedPaths: text('Allowed paths', '白名单'),
      anyPath: text('Any path', '不限制'),
      outOfScope: text('Failing tests outside the allowed paths', '白名单外的失败测试'),
      none: text('None', '无'),
      lastError: text('Last error', '最后错误'),
      calls: text('Model calls', '模型调用'),
      gateOutput: text('Last gate output', '最后一次门禁输出'),
    },
    errors: {
      RUN_NOT_FAILED: text('The run is no longer failed. Refresh it to see where it stands.', '运行已不在失败状态，请刷新查看最新情况。'),
      DIAGNOSIS_IN_PROGRESS: text('A diagnosis is already running for this run.', '本次运行已有诊断正在进行。'),
      DIAGNOSIS_STALE: text(
        'This diagnosis belongs to an earlier failure, so the diagnosis was read again. Choose from the latest one, or retry without it.',
        '当前诊断已过期，已自动刷新最新结果，请重新选择或直接重试。',
      ),
      RUN_LIMIT_REACHED: text('The run has reached its usage limit, so no model was called.', '运行已达用量上限，未调用模型。'),
      NO_READ_ONLY_TARGET: text('No ready model can run a read-only diagnosis.', '无支持只读诊断的就绪模型。'),
      PROVIDER_ERROR: text('The model call failed. Try again or pick another model.', '模型调用失败，请重试或切换模型。'),
      UNKNOWN_DIAGNOSIS: text(
        'This diagnosis is not complete or no longer exists. Read the diagnosis again.',
        '该诊断尚未完成或已不存在，请刷新诊断状态。',
      ),
      RUN_BUSY: text(
        'The run is busy or another run is active in this repository. Wait for it to finish, then retry.',
        '当前运行正忙，或本仓库存在其他进行中的运行，请等待结束后重试。',
      ),
    },
    requestRejected: (detail: string) => text(`The server rejected this request: ${detail}`, `服务端拒绝了请求：${detail}`),
  };
}

function revisionMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    title: text('Request changes', '提出修改'),
    note: text('Describe the changes', '描述需要修改的内容'),
    placeholder: text('What should change?', '需要修改什么？'),
    submit: text('Start revision', '开始修改'),
    submitting: text('Starting revision...', '正在开始修改……'),
    required: text('Describe the requested changes.', '请描述需要修改的内容。'),
    created: text('Revision started.', '修改任务已启动。'),
    context: text('Previous failure context', '之前的失败上下文'),
    parent: text('Previous run', '上一次运行'),
    child: text('Revision run', '修改后的运行'),
    inheritedWorkflow: text(
      'The revision uses the previous run\'s workflow and team; the server checks their readiness again.',
      '修订沿用上一次运行的工作流和阵容，服务端会再次检查其就绪状态。',
    ),
  };
}

function lineupMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    title: text('Team lineup', '阵容'),
    firstUse: {
      title: text('Recommended lineup', '推荐阵容'),
      accept: text('Use recommended lineup', '使用推荐阵容'),
      manual: text('Configure it myself', '我自己配置'),
      saving: text('Saving lineup...', '正在保存阵容……'),
      failed: text('Could not save the lineup. Please try again.', '保存阵容失败，请重试。'),
      blocked: text('Go back to accept the recommended lineup or change a role here.', '请回上一步接受推荐阵容，或在这里修改一个角色。'),
      autoTeamHint: text('Confirm a lineup in Guided Studio first.', '请先在引导里确认阵容。'),
      newModel: text('New model available', '有新型号'),
    },
    description: text(
      'Pick a tool, model and thinking effort for each role, for this run only. To reuse the team later, open Settings > Roles and lineups and choose Save current lineup.',
      '配置本次运行各角色的工具、模型与思考强度（长期复用请在「设置 → 角色与阵容」保存）。',
    ),
    leanNote: text(
      'The lean flow calls only these two roles. Turn the lean flow off above to change the others.',
      '精简流程仅使用以下两个角色；如需调整其他角色，请先关闭精简流程。',
    ),
    open: text('Adjust team', '调整阵容'),
    close: text('Close team lineup', '关闭阵容'),
    role: text('Role', '角色'),
    provider: text('Tool', '工具'),
    channel: text('Channel', '渠道'),
    model: text('Model', '模型'),
    effort: text('Thinking effort', '思考强度'),
    defaultModel: text('Tool default', '工具默认'),
    preset: text('Workflow preset', '工作流预设'),
    useRecommendation: text('Use recommended team', '使用推荐阵容'),
    save: text('Apply team', '应用阵容'),
    cancel: text('Cancel', '取消'),
    unavailable: text('This selection is not ready.', '此选项尚未就绪。'),
    missing: text('No complete team is available.', '没有可用的完整阵容。'),
    changed: text('Team updated.', '阵容已更新。'),
    sceneMode: {
      domains: {
        backend: text('Backend', '后端'),
        frontend: text('Frontend', '前端'),
        copy: text('Writing', '文案'),
      },
      scenes: {
        backend_core: text('Backend core', '后端核心'),
        backend_bulk: text('Backend bulk', '后端批量'),
        frontend_core: text('Frontend core', '前端核心'),
        frontend_bulk: text('Frontend bulk', '前端批量'),
        copy_core: text('Writing core', '文案核心'),
        copy_bulk: text('Writing bulk', '文案批量'),
      },
      slots: {
        review: text('Review', '评审'),
        execute: text('Build', '执行'),
      },
      sceneColumn: text('Task type', '任务类型'),
      useLineup: text('Lineup default', '沿用阵容'),
      offer: {
        title: text('Turn on task routing?', '开启任务分工？'),
        intro: (models: number, families: number) => text(
          `Found ${models} usable models across ${families} families. When on, build and per-task review route to the models below by task type.`,
          `检测到 ${families} 家厂商共 ${models} 个可用模型，开启后将按任务类型自动分配执行与评审模型。`,
        ),
        fallback: text(
          'When a routed model is unavailable, the lineup model for that role takes over.',
          '分工模型不可用时，自动回退至阵容中对应角色的模型。',
        ),
        ranking: (date: string) => text(
          `Some picks were filled using the ${date} Arena leaderboard.`,
          `部分推荐位已按 ${date} 的 Arena 榜单自动补位。`,
        ),
        where: (settingsName: string, section: string, group: string) => text(
          `Change or toggle this anytime in ${settingsName} > ${section} > ${group}.`,
          `之后可在「${settingsName} > ${section} > ${group}」中随时开关或调整。`,
        ),
        turnOn: text('Turn on', '开启'),
        keepOff: text('Keep off', '保持关闭'),
        saveFailed: text('Could not save. Please try again.', '保存失败，请重试。'),
      },
      launchLine: text(
        'Task routing on: build and per-task review route by task type, with lineup fallback.',
        '任务分工已开启：执行和逐任务评审按任务类型分配，不可用时切回阵容。',
      ),
      launchAdjust: text('Adjust', '调整'),
      settings: {
        switchLabel: text('Task routing', '任务分工'),
        switchDescription: text(
          'Route build and per-task review by task type. Falls back to the lineup when unavailable.',
          '按任务类型分配执行和逐任务评审模型，不可用时改用阵容。',
        ),
        model: text('Model', '模型'),
        effort: text('Effort', '思考强度'),
        cellLabel: (scene: string, slot: string, field: string) => text(
          `${scene}, ${slot}, ${field}`,
          `${scene}的${slot}${field}`,
        ),
        fallbackNote: (core: string, bulk: string, review: string) => text(
          `Unassigned or unavailable slots use the lineup: ${core} for core build, ${bulk} for bulk build, ${review} for review.`,
          `未单独指定或模型不可用时按阵容兜底：核心执行用「${core}」，批量执行用「${bulk}」，评审用「${review}」。`,
        ),
        coreReviewNote: text(
          'A core review slot left on the lineup default gets no per-task review; the milestone review covers it.',
          '核心任务的评审设为「沿用阵容」时不做逐任务评审，由里程碑评审把关。',
        ),
        dropped: (scene: string, slot: string, target: string) => text(
          `${scene} (${slot}): ${target} is unavailable; using lineup.`,
          `${scene}（${slot}）：${target} 暂不可用，已改用阵容。`,
        ),
        adjusted: (scene: string, slot: string, before: string, after: string) => text(
          `${scene} (${slot}): ${before} changed to ${after} (the saved setting is not supported).`,
          `${scene}（${slot}）：${before} 已调整为 ${after}（原设置不受支持）。`,
        ),
        restore: text('Reset to recommended', '恢复推荐分工'),
      },
    },
  };
}

// The recommendation reason names match the server's workflow.<reason_code> keys.
function recommendationMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    title: text('Recommended plan', '推荐方案'),
    fallback: text('A fallback was selected', '已选择备用方案'),
    size: text('Project size', '项目规模'),
    small: text('Small', '小型'),
    medium: text('Medium', '中型'),
    large: text('Large', '大型'),
    sizeWords: {
      small: text('small', '小型'),
      medium: text('medium-sized', '中型'),
      large: text('large', '大型'),
    },
    unknownSize: text('Size not specified', '未指定规模'),
    unknownReason: text('Review the recommended workflow and team.', '请检查推荐的工作流和阵容。'),
    mode: text('Workflow', '工作流'),
    interactive: text('Interactive', '交互模式'),
    overnight: text('Automatic build', '自动施工'),
    panel: text('Specialist panel', '专家小组'),
    panelHelp: text(
      'Before building, several models review the plan from different angles. Safer, but slower and uses more credits.',
      '施工前由多个模型从不同维度审阅计划，结果更稳妥，但耗时更长、消耗更多额度。',
    ),
    panelUnavailable: text('Not available right now: ', '暂不可用：'),
    panelPartial: text(
      'Some specialists are not ready ({names}); the panel would run with the others.',
      '部分专家未就绪（{names}），开启后将由其余专家审阅。',
    ),
    panelMembers: text('Specialists for this run:', '本次运行的专家：'),
    panelRanking: text(
      'Picked by Arena leaderboard ranks as of {date} (Arena, CC BY 4.0).',
      '按 Arena 排行榜 {date} 的排名选出（数据来自 Arena，CC BY 4.0）。',
    ),
    panelCustom: text('You chose these specialists.', '当前为手动配置的专家阵容。'),
    panelEdit: text('Change specialists', '调整专家'),
    panelEditNote: text(
      'Pick the tool, model and thinking effort for each angle. The three angles stay the same.',
      '为各审阅维度配置工具、模型与思考强度（审阅维度固定不变）。',
    ),
    panelSameModel: text(
      'All the specialists are the same model. Pick a different model for at least one of them, or the run cannot start.',
      '专家成员不能全部使用同一模型，请至少为一名专家更换模型。',
    ),
    panelReset: text('Use the recommended specialists', '恢复推荐专家'),
    panelAutoTeam: text('Auto-assemble specialists next time', '下次自动组队'),
    panelAutoTeamHint: text(
      'On by default. Your edits always win for this run; turn off to reuse your last custom specialists next time.',
      '默认自动组队（本次手动调整始终优先），关闭后下次沿用上次配置。',
    ),
    panelSaveReminder: text(
      'These specialists apply to this run only. Once the run starts they are remembered, so you can restore them next time in one click.',
      '仅用于本次运行，启动后会自动记住，下次可一键恢复。',
    ),
    panelRestoreLast: text('Restore last custom specialists', '恢复上次手动配置'),
    crossReviewHelp: text(
      "After the specialists report, one specialist per model reads the other models' reports, endorses or challenges each point with evidence, and then the synthesizer combines them.",
      '各专家先互审报告并附证据提出支持或质疑，再交由汇总模型裁决。',
    ),
    panelPerspectives: {
      'UX & Copy': text('UX & Copy', '体验与文案'),
      'Visual & Structure': text('Visual & Structure', '视觉与结构'),
      'Source & Safety': text('Source & Safety', '事实与严谨性'),
    } as Record<string, string>,
    substitutions: text('Provider substitutions', '服务商替换'),
    previousTeam: text('Previous team retained', '已保留原阵容'),
    sizeChanged: text('Project size changed', '项目规模已变化'),
    headlines: {
      small_eco: text(
        'This is a {size} project, so a lean team will build it automatically.',
        '评估为{size}项目，建议使用精简阵容自动施工。',
      ),
      medium_relay: text(
        'This is a {size} project, so the team below will build it automatically.',
        '评估为{size}项目，建议使用下方阵容自动施工。',
      ),
      large_panel: text(
        'This is a {size} project, so specialists review the plan first and the team below builds it automatically.',
        '评估为{size}项目，建议先由专家小组审阅计划，再由下方阵容自动施工。',
      ),
      large_relay: text(
        'This is a {size} project. The team below will build it automatically; the specialist panel is not fully ready.',
        '评估为{size}项目，建议直接自动施工（专家小组尚未完全就绪）。',
      ),
      custom_lineup_kept: text(
        'This is a {size} project, and your own team below will build it automatically.',
        '评估为{size}项目，将按手动配置的阵容自动施工。',
      ),
      no_lineup: text('No ready team yet. Connect a coding tool in Workspace first.', '暂无就绪阵容，请先在「工作区」配置编程工具。'),
    },
    reasons: {
      size_from_model: text('The architect model sized this as a {size} project.', '架构模型评估为{size}项目。'),
      size_estimated: text('Judged a {size} project from what the blueprint lists.', '根据蓝图内容评估为{size}项目。'),
      size_defaulted_to_medium: text('No size was given, so it is treated as medium-sized.', '未指定项目规模，默认按中型处理。'),
      small_eco: text(
        'Planning and review keep strong models; the building work uses faster, cheaper ones.',
        '规划与评审使用高阶模型，编码执行使用更快速、经济的模型。',
      ),
      medium_relay: text('Planning, implementation, and milestone review use dedicated roles.', '规划、施工和里程碑评审由各自的角色负责。'),
      large_panel: text('Every specialist is ready, so the panel can review the plan first.', '所有专家都已就绪，可以先审阅计划。'),
      large_relay: text(
        'The tactical planner breaks down the work before implementation and milestone review.',
        '战术规划角色先拆解任务，执行和里程碑评审角色再接力。',
      ),
      effort_adjusted: text(
        'A saved thinking-effort setting was not offered by its tool, so it was changed to one that is.',
        '已保存阵容中的部分思考强度不受当前工具支持，已自动调整为兼容档位。',
      ),
      custom_lineup_kept: text('You changed the team yourself, so it is kept as it is.', '已保留手动调整的阵容配置。'),
      eco_model_unavailable: text('No lighter model is ready, so the regular team is used.', '无就绪的轻量模型，已切换为常规阵容。'),
      provider_substituted: text('A tool that is not ready was replaced with a ready one.', '部分工具未就绪，已自动替换为可用工具。'),
      no_ready_provider: text(
        'No tool is ready. Set up a coding tool or an API key in Workspace.',
        '暂无就绪工具，请在「工作区」配置编程工具或 API 密钥。',
      ),
      lineup_unavailable: text('A complete ready team could not be put together.', '无法组建完整的就绪阵容。'),
      synthesizer_not_configured: text('The panel has no summarizing model set up.', '专家小组未配置汇总模型。'),
      synthesizer_provider_unavailable: text('The tool that summarizes the panel is not ready.', '专家小组汇总工具未就绪。'),
      synthesizer_credentials_missing: text('The tool that summarizes the panel needs an API key.', '专家小组的汇总工具缺少接口密钥。'),
      panelist_unavailable: text('No panel specialist is ready.', '专家小组无就绪成员。'),
      panel_needs_two_models: text(
        'The specialist panel needs at least two different models, and only one is ready. Reviewing with the same model again adds little.',
        '专家小组至少需要两个不同模型，目前仅有一个可用。',
      ),
      panelist_not_ready: text('Some panel specialists are not ready: {names}.', '以下专家未就绪：{names}。'),
    },
  };
}

function launchPolicyMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    title: text('Subscription-only mode', '仅用已确认套餐'),
    description: text(
      'When on, this run uses subscription tools only. If one hits its limit, it will not switch to a pay-as-you-go API channel.',
      '开启后，本次运行只使用已确认有套餐的服务商；额度用尽或限流时，不会切换到按量计费的 API。',
    ),
    fallbackTitle: text('Channel fallback order', '服务商备用顺序'),
    fallbackAria: text('Channel fallback summary', '服务商备用摘要'),
    empty: text('No roles in this lineup yet.', '当前阵容还没有角色。'),
    blockedTitle: text('This lineup includes pay-as-you-go channels', '当前阵容包含按量计费的服务商'),
    blockedBody: text(
      'Turn the switch off, or change these channels to subscription tools before starting.',
      '请关闭此开关，或先将以下服务商换成套餐工具后再启动。',
    ),
  };
}

// M3 Guided contract: all new Guided leaf copy lives under guided.m3.
function guidedM3Messages(locale: Locale) {
  const text = textFor(locale);
  const recommendation = recommendationMessages(locale);
  const sessionChanged = text(
    'The session changed during this turn. Reload it before retrying.',
    '本轮进行期间会话发生变化，请重新加载后再试。',
  );
  return {
    stepper: {
      aria: text('Guided progress', '引导进度'),
      setup: text('Workspace', '工作区'),
      blueprint: text('Blueprint', '蓝图'),
      build: text('Build', '施工'),
      signoff: text('Sign-off', '验收'),
      current: text('Current step', '当前步骤'),
      completed: text('Completed step', '已完成步骤'),
    },
    cliSummary: {
      title: text('Coding tools', '编程工具'),
      ready: text('Ready', '已就绪'),
      needsSignIn: text('Sign-in needed', '需要登录'),
      missing: text('Not installed', '未安装'),
      prerequisite: text('Prerequisite needed', '缺少前置依赖'),
      scan: text('Scan tools', '扫描工具'),
      scanning: text('Scanning tools...', '正在扫描工具……'),
      rescan: text('Scan again', '重新扫描'),
      details: text('Show tool details', '查看工具详情'),
      hideDetails: text('Hide tool details', '收起工具详情'),
      empty: text('No coding tools found yet.', '尚未找到编程工具。'),
    },
    installConfirm: {
      title: text('Install coding tool?', '安装编程工具？'),
      description: text(
        'This runs the command below on this computer. After it installs, you usually still need to click Sign in.',
        '将在本机运行下面这条命令。装好后一般还要点「登录」完成授权。',
      ),
      command: text('Installation command', '安装命令'),
      confirm: text('Install', '安装'),
      cancel: text('Cancel', '取消'),
      installing: text('Installing...', '正在安装……'),
      success: text('Installation finished. Scan again to check readiness.', '安装已完成，请重新扫描以检查状态。'),
      failed: text('Installation failed.', '安装失败。'),
    },
    signin: {
      title: text('Sign in to continue', '登录后继续'),
      description: text('Complete sign-in in the opened window, then scan again.', '在打开的窗口中完成登录，然后重新扫描。'),
      action: text('Open sign-in', '打开登录'),
      opening: text('Opening sign-in...', '正在打开登录……'),
      highlight: text('Sign-in is required for this tool.', '此工具需要登录。'),
      failed: text('Could not open sign-in.', '无法打开登录窗口。'),
    },
    l0Model: {
      label: text('Architect model', '架构模型'),
      auto: text('Automatic selection', '自动选择'),
      selected: text('Selected model', '已选模型'),
      unavailable: text('No ready models found.', '没有找到就绪模型。'),
      loading: text('Loading models...', '正在加载模型……'),
      failed: text('Could not load models.', '无法加载模型。'),
      retry: text('Retry loading models', '重新加载模型'),
      change: text('Change model', '切换模型'),
      recommended: text('Recommended', '推荐'),
      toolNotReady: text('Tool not ready', '工具未就绪'),
    },
    brainstorm: {
      respondingModel: text('Responded with', '实际回复模型'),
      requestedModel: text('Requested model', '请求的模型'),
      modelUnknown: text('Model not reported', '未报告模型'),
      offlineGuard: text(
        'The model did not reply this time; the blueprint keeps the previous round.',
        '模型这次没有回复，蓝图保持上一轮的内容。',
      ),
      retry: text('Try again', '重试'),
      retrying: text('Retrying...', '正在重试……'),
      preservedDraft: text('Your current draft is preserved.', '当前草稿已保留。'),
      stale: sessionChanged,
      workspaceChanged: text(
        'The workspace changed. Reopen the original project before sending again.',
        '工作区已切换。请重新打开原项目后再发送。',
      ),
      reload: text('Reload session', '重新加载会话'),
    },
    launch: launchMessages(locale),
    launchPolicy: launchPolicyMessages(locale),
    lineup: lineupMessages(locale),
    recommendation,
    workflowSwitch: {
      label: recommendation.mode,
      switchToPanel: text('Switch to specialist panel', '改用专家小组'),
      switchToOvernight: text('Switch to automatic build', '改用自动施工'),
      switchToInteractive: text('Switch to interactive', '改用交互模式'),
      switchAction: text('Switch workflow', '切换工作流'),
      dismiss: text('Keep current', '保持当前'),
      panel: recommendation.panel,
      overnight: recommendation.overnight,
      interactive: recommendation.interactive,
      disabled: text('The specialist panel is not available right now.', '专家小组暂不可用。'),
      changed: text('Workflow updated.', '工作流已更新。'),
    },
    humanGate: {
      title: text('Decision needed', '需要决策'),
      description: text('Review the current decision before continuing.', '继续之前，请检查当前决策。'),
      task: text('Task', '任务'),
      run: text('Run', '运行'),
      note: text('Your note', '决策说明'),
      approve: text('Approve', '通过'),
      reject: text('Request changes', '提出修改'),
      submit: text('Submit decision', '提交决策'),
      submitting: text('Submitting...', '正在提交……'),
      close: text('Close', '关闭'),
      stale: text('This decision is no longer available. Refresh the run.', '此决策已不可用，请刷新运行状态。'),
      failed: text('Could not submit the decision.', '无法提交决策。'),
    },
    failed: {
      title: text('Build failed', '施工失败'),
      description: text('Review the failure details and decide how to continue.', '查看失败详情，决定如何继续。'),
      details: text('Failure details', '失败详情'),
      noDetails: text('No failure details were reported.', '未上报失败详情。'),
      retry: text('Retry failed work', '重试失败任务'),
      replan: text('Stop & replan', '停止并重新规划'),
      stopping: text('Stopping...', '正在停止…'),
      replanHint: text('Stop the run, then revise the blueprint using the failure context.', '停止运行后，结合失败上下文修改蓝图。'),
      decisionTitle: (shortId: string) => text(
        `Run ${shortId} failed and needs a decision from you`,
        `运行 ${shortId} 已失败，需人工决策`,
      ),
      retryHint: text(
        'Retry runs the failed tasks and milestones again with fresh attempts. Work that already passed is kept.',
        '重置失败任务与里程碑的重试次数并重跑，已通过部分保持不变。',
      ),
      later: text('Decide later', '稍后处理'),
    },
    diagnosis: diagnosisMessages(locale),
    signOff: signOffDetailMessages(locale),
    revision: revisionMessages(locale),
    rollback: {
      title: text('Roll back changes', '回退改动'),
      mode: text('Choose what to restore', '选择恢复范围'),
      revertRevision: text('Undo latest revision', '撤销最近一次修改'),
      abandonAll: text('Abandon all revisions', '放弃全部修改'),
      undo: text('Undo merged changes', '撤销已合并改动'),
      serverChecksHead: text(
        'If the base branch has newer commits after the merge, nothing is undone and a manual revert command is shown instead.',
        '若基准分支已有新提交，将取消自动撤销并给出手动命令。',
      ),
      confirm: text('Confirm rollback', '确认回退'),
      cancel: text('Cancel', '取消'),
      working: text('Rolling back...', '正在回退……'),
      restored: text('Restored to commit', '已恢复到提交'),
      paused: text('The run is paused after rollback. Resume it or replan the blueprint.', '回退后运行已暂停，可以继续运行或重新规划蓝图。'),
      moved: text(
        'The base branch has newer commits after this merge, so it cannot be undone automatically.',
        '合并后基准分支已有新提交，无法自动撤销。',
      ),
    },
    drift: {
      title: text('The base branch changed', '基准分支发生变化'),
      description: text(
        'The result will be integrated with the current base and its checks rerun before merge.',
        '合并前将改动与当前基准整合，并重新运行检查。',
      ),
      conflict: text(
        'The conflict was found in an isolated worktree; your project folder was not changed. Resolve the conflicts in the files below, then try again.',
        '在隔离工作树中检测到冲突（未改动项目目录），请解决以下文件冲突后重试。',
      ),
      gateFailed: text('After integrating with the latest base, the checks below failed.', '与最新基准整合后，以下检查未通过。'),
      baseMoved: text('The base changed during approval. Retry to check the latest commit.', '验收期间基准分支发生变化，请重试以检查最新提交。'),
      branchMoved: text('The run changed during approval. Refresh it before trying again.', '验收期间运行发生变化，请刷新后重试。'),
      dirty: text('Commit or stash workspace changes before approval.', '验收前请提交或暂存工作区改动。'),
    },
    session: {
      loading: text('Loading session...', '正在加载会话……'),
      loadFailed: text('Could not load the session.', '无法加载会话。'),
      saveFailed: text('Could not save the session. Retry before continuing.', '无法保存会话，请重试后再继续。'),
      retrySave: text('Retry saving', '重试保存'),
      unsavedDraft: text('This tab has unsaved blueprint edits for this project.', '此标签页保留了该项目尚未保存的蓝图编辑。'),
      restoreDraft: text('Restore blueprint draft', '恢复蓝图草稿'),
      reset: text('Start a new session', '开始新会话'),
      resetConfirm: text(
        'Discard the saved draft and start a new session? This does not stop an existing run.',
        '丢弃已保存草稿并开始新会话？已有运行不会因此停止。',
      ),
      cancel: text('Cancel', '取消'),
      confirmReset: text('Discard and reset', '丢弃并重置'),
      draftTitle: text('Blueprint draft', '蓝图草稿'),
      resetFailed: text('Could not reset the session. Try again.', '重置会话失败，请重试。'),
    },
    errors: {
      RUN_SUPERSEDED: text('This run has been replaced by a newer run.', '此运行已被新的运行替代。'),
      RUN_STALE: text('The run changed. Refresh its status and try again.', '运行状态已变化，请刷新后重试。'),
      RUN_BUSY: text('The run is busy. Wait for the current operation to finish.', '运行正忙，请等待当前操作完成。'),
      STOP_PENDING: text('The stop is still settling. Retry after the work stops.', '停止请求仍在处理中，请等待任务停止后重试。'),
      INTEGRATION_CONFLICT: text('The result conflicts with the current base.', '结果与当前基准存在冲突。'),
      GATE_FAILED: text('An integration check failed.', '整合后的检查失败。'),
      GATE_EXECUTION_FAILED: text('An integration check could not run.', '整合后的检查无法运行。'),
      INVALID_GATES: text('The configured checks could not be read.', '无法读取已配置的检查。'),
      BASE_MOVED: text('The base changed during approval. Retry approval.', '验收期间基准发生变化，请重新验收。'),
      BASE_CHECKED_OUT: text('The base branch is checked out in another worktree.', '基准分支已在其他工作树中检出。'),
      DIRTY_WORKTREE: text('Commit or stash workspace changes first.', '请先提交或暂存工作区改动。'),
      MERGE_NOT_HEAD: text(
        'The base has advanced beyond this merge. Review the revert guidance.',
        '基准分支已有后续提交，请查看撤销建议。',
      ),
      LAUNCH_KEY_CONFLICT: text('This launch request belongs to another run.', '此启动请求属于另一次运行。'),
      LAUNCH_FAILED: text('The build could not be started.', '无法开始施工。'),
      REVISION_FAILED: text('The revision could not be started.', '无法启动修改任务。'),
      INTEGRATION_FAILED: text('The result could not be integrated.', '无法整合运行结果。'),
      GIT_ERROR: text('The Git operation failed.', '版本控制操作失败。'),
      LAUNCH_PREFLIGHT: text('The selected workflow is no longer ready.', '所选工作流已不再就绪。'),
      READINESS_UNAVAILABLE: text('Provider readiness could not be checked.', '无法检查服务商是否就绪。'),
      SESSION_IO_ERROR: text('The session could not be read or saved.', '无法读取或保存会话。'),
      BRAINSTORM_SESSION_CHANGED: sessionChanged,
      unknown: text('The operation failed. Review the details and try again.', '操作失败，请查看详情后重试。'),
    },
    readiness: locale === 'en' ? WORKSPACE_EN.readiness : WORKSPACE_ZH.readiness,
  };
}

const GUIDED_M3_EN = guidedM3Messages('en');

type StringShape<T> = T extends string ? string
  : T extends (...args: never[]) => string ? T
  : { [K in keyof T]: StringShape<T[K]> };
export type GuidedM3Messages = StringShape<typeof GUIDED_M3_EN>;
const GUIDED_M3_ZH: GuidedM3Messages = guidedM3Messages('zh');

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

function approvalPolicyMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    projectTitle: text('Default approval policy', '默认审批策略'),
    runTitle: text('Run approval policy', '本次运行审批策略'),
    currentPreset: text('Selected preset', '当前档位'),
    presets: {
      step_by_step: text('Step by step', '步步确认'),
      smart_guard: text('Smart guard', '智能托管'),
      final_gate_only: text('Final gate only', '仅最终验收把关'),
      custom: text('Custom', '自定义'),
    } satisfies Record<ApprovalPreset, string>,
    recommended: text('Recommended', '推荐'),
    required: text('Always on', '始终开启'),
    gates: text('Approval gates', '审批关卡'),
    enabledGates: text('Enabled human approval gates', '已开启的人工审批点'),
    gateCount: (enabled: number, total: number) => text(`Enabled ${enabled} of ${total}`, `已开启 ${enabled}/${total} 项`),
    kindLabels: {
      task_scope_amendment: text('Task scope amendment', '任务范围修订'),
      milestone_amendment: text('Milestone amendment', '里程碑范围修订'),
      milestone_signoff: text('Milestone sign-off', '里程碑验收'),
      final_merge: text('Final approval before merging into main', '合并到主分支前最终验收'),
      merge_conflict: text('Merge conflict', '合并冲突'),
      general: text('General decision', '一般裁决'),
    } satisfies Record<ApprovalGate | Exclude<DecisionKind, 'plan_signoff'>, string>,
    hardFloor: text(
      "Always on, whatever the preset: changes stay inside each task's allowed paths (physical whitelist) and the symlink guard blocks links that escape them; the run pauses at a run limit ([limits]); Git merge conflicts and the final merge always need your decision.",
      '所有档位均强制生效：严守路径白名单与符号链接隔离，触及上限自动暂停，合并冲突与最终合并均需人工确认。',
    ),
    changeForLaunch: text('Change approval policy', '调整审批策略'),
    changeForRun: text('Change policy for this run', '调整本次运行的审批策略'),
    useProjectDefault: text('Use project default', '使用项目默认策略'),
    useInheritedPolicy: text('Use inherited policy', '沿用继承策略'),
    save: text('Save approval policy', '保存审批策略'),
    saved: text('Approval policy saved', '审批策略已保存'),
    saveFailed: text('Could not save the approval policy', '无法保存审批策略'),
    unavailable: text('Approval policy unavailable', '暂无审批策略'),
    version: (version: number) => text(`Policy version ${version}`, `策略版本 ${version}`),
    decisionChanged: text(
      'The decision or approval policy changed. Review the latest state and try again.',
      '等待项或审批策略已变更。请核对最新状态后重试。',
    ),
    autoApproveSameKind: text(
      'Auto-approve this kind for the rest of this run, including ones already waiting (project default unchanged)',
      '本次运行自动放行同类审批（含当前待处理项，不影响项目默认）',
    ),
    applyPolicyAndContinue: (count: number) => text(
      `Apply new policy to ${count} ${count === 1 ? 'item' : 'items'} and continue`,
      `按新策略放行 ${count} 项并继续`,
    ),
    effects: {
      task_scope_amendment: text('Send eligible scope gaps to milestone close-out for repair.', '将范围缺口延后至里程碑收口时统一补齐。'),
      milestone_amendment: text('Retry repairs within the approved scope up to the review retry limit.', '在已批准范围内继续修复，直至通过评审或达到重试上限。'),
      milestone_signoff: text('Record the milestone sign-off so the next milestone can start.', '登记里程碑验收，允许进入下一里程碑。'),
      merge_conflict: text('Resolve the Git merge conflict before continuing.', '先解决 Git 合并冲突，再继续运行。'),
      general: text('Review the blocker and decide whether the run can continue.', '查看阻塞原因并决定是否继续运行。'),
    } satisfies Record<Exclude<DecisionKind, 'plan_signoff'>, string>,
    humanApproval: text('Human approval', '人工批准'),
    policyAutoHandled: text('Policy auto-handled', '策略自动处理'),
    openDeferrals: (count: number) => text(`Open scope deferrals (${count})`, `待补齐的范围缺口（${count} 项）`),
    eventLabels: {
      scope_deferred: text('Scope deferred', '范围缺口已延后'),
      scope_deferred_resolved: text('Scope deferral resolved', '延后的范围缺口已补齐'),
      auto_approved: text('Auto-approved by policy', '已按策略自动放行'),
      approval_policy_updated: text('Approval policy updated', '审批策略已更新'),
      waiting_human_decision: text('Waiting for human decision', '等待人工裁决'),
      milestone_signoff_recorded: text('Milestone sign-off recorded', '已登记里程碑验收'),
      scope_deferred_fix_started: text('Deferred scope repair started', '开始补齐范围缺口'),
      scope_deferred_fix_finished: text('Deferred scope repair finished', '范围缺口补齐流程已结束'),
    },
  };
}

function diagnosisSettingsMessages(locale: Locale) {
  const text = textFor(locale);
  const diagnosis = locale === 'en' ? GUIDED_M3_EN.diagnosis : GUIDED_M3_ZH.diagnosis;
  return {
    title: diagnosis.title,
    autoDiagnose: text('Diagnose failures automatically (read-only)', '失败后自动诊断（只读）'),
    autoDiagnoseHelp: text(
      'After a run fails, a different model reads the failure in a read-only copy of the repository and suggests what to do. Each diagnosis is a model call that counts toward the run limits.',
      '运行失败后，由另一个模型在只读副本中分析原因并给出建议（计入调用上限）。',
    ),
    model: diagnosis.dialog.modelChoice,
    modelHelp: text(
      'Defaults to automatic selection (prefers a model different from the failed executor). Changing this takes effect on the next diagnosis; if the chosen model is unavailable, it falls back to automatic selection.',
      '默认按系统顺序自动选择（优先与失败执行器异构）。修改后下次自动诊断立即生效；若所选模型当前不可用，将自动回退到默认顺序。',
    ),
    modelAuto: text('Automatic (default order)', '自动（按默认顺序）'),
    modelNeedsAuto: text('Used only when automatic diagnosis is on.', '仅在开启「失败后自动诊断」时生效。'),
    autoApply: text('Apply the suggested action after a diagnosis', '自动执行诊断建议'),
    autoApplyHelp: text('When this is off, every suggested action waits for you to confirm it.', '关闭后，所有诊断建议均需人工确认。'),
    autoApplyNeedsAuto: text(
      'Acts only on suggestions from automatic diagnosis, so it has no effect while that is off.',
      '仅在开启「自动诊断」时生效。',
    ),
    loadFailed: text('The diagnosis settings could not be read.', '无法读取失败诊断设置。'),
    saved: text('Diagnosis settings saved', '失败诊断设置已保存'),
    confirm: {
      title: text('Apply suggested actions without asking?', '允许自动执行诊断建议？'),
      consequence: text(
        'While a run is unattended overnight, the engine may follow the suggested action on its own: add files to the allowed paths of a task or extend the gate timeout, then retry. Retries call models and cost money.',
        '无人值守时，系统可能按建议自动放宽路径白名单、延长门禁超时并重试，会产生额外模型费用。',
      ),
      oncePerFailure: text('At most one action is applied for each failure.', '每次失败至多自动执行一次。'),
      replanNeedsYou: text('Stopping and replanning always needs your confirmation.', '停止并重新规划始终需人工确认。'),
      mergeNeedsYou: text('You still review and accept the final merge.', '最终合并仍需人工验收。'),
      enable: text('Enable anyway', '仍要开启'),
      cancel: diagnosis.confirm.cancel,
    },
  };
}

function notificationSettingsMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    permission: text('Browser notifications', '浏览器通知'),
    granted: text('Allowed', '已允许'),
    denied: text('Blocked', '已阻止'),
    default: text('Permission needed', '尚未授权'),
    unsupported: text('Unavailable', '不可用'),
    test: text('Notification channel test', '通知通道测试'),
    testing: text('Testing...', '正在测试…'),
    projectChannels: text('Project channels (baton.toml)', '项目通知通道（baton.toml）'),
    deniedHelp: text(
      'Click the site settings icon at the left of the address bar, allow notifications for this site, then come back.',
      '请点击地址栏左侧的网站设置图标，允许通知后返回此页。',
    ),
    noChannels: text(
      'No channel is configured. Set up a webhook, Windows desktop notification or terminal bell in the repository baton.toml, then test again.',
      '未检测到已配置的通道。在仓库的 baton.toml 中配置 Webhook、Windows 桌面通知或终端响铃后再测试。',
    ),
    sent: text('Sent', '已发送'),
    failed: text('Failed', '失败'),
    skipped: text('Skipped', '已跳过'),
    quietHoursTitle: text('Quiet hours', '安静时段'),
    quietHoursEnabled: text('Enable quiet hours', '启用安静时段'),
    quietHoursHelp: text(
      'Quiet hours only defer "ready for final gate" and "long cooldown" alerts. Alerts needing your attention are sent immediately, and deferred items stay in the inbox.',
      '安静时段只暂缓「可以验收了」和「长时间冷却」两类提醒。需要你处理的提醒照常发送，被暂缓的内容留在收件箱里。',
    ),
    quietHoursStart: text('Start time (HH:MM)', '开始时间（HH:MM）'),
    quietHoursEnd: text('End time (HH:MM)', '结束时间（HH:MM）'),
    quietHoursTimezone: text('Time zone (optional)', '时区（可选，留空跟随本机）'),
    quietHoursTimezonePlaceholder: text('Local time zone', '跟随本机时区'),
    quietHoursSave: text('Save settings', '保存设置'),
    quietHoursSaving: text('Saving...', '保存中…'),
    quietHoursSaved: text('Notification settings saved.', '通知设置已保存。'),
    quietHoursLoadFailed: text('Could not load notification settings.', '无法加载通知设置。'),
    quietHoursConflict: text('Workspace changed elsewhere. Local edits were kept; please review and save again.', '工作区已在别处切换，已保留本地修改，请核对后再保存。'),
    quietHoursSaveFailed: text('Could not save notification settings.', '保存通知设置失败。'),
    quietHoursLocalOnly: text('Settings can only be changed on the local desktop.', '通知设置仅支持在本机桌面端修改。'),
    prefsTitle: text('How to alert you', '提醒方式'),
    prefsEvents: text('What to alert you about', '提醒哪些事'),
    prefsEnabled: text('Enable engine notifications', '启用引擎通知'),
    prefsEnabledHelp: text('The engine sends these itself, so they arrive even when this page is closed.', '由引擎直接提醒，关掉这个页面也能收到。'),
    prefsMasterOff: text('The options below cannot be changed until you turn this on.', '打开后才能修改下面的选项。'),
    prefsDisabled: text('Turn on "Enable engine notifications" first.', '先打开「启用引擎通知」才能修改。'),
    quietHoursStillApply: text('These also cover browser notifications and sounds, so you can set them while engine notifications are off.', '浏览器通知和提示音也按安静时段暂缓，所以没开引擎通知时也能设置。'),
    prefsDesktopToast: text('Windows desktop notification', 'Windows 桌面通知'),
    prefsTerminalBell: text('Terminal bell', '终端提示音'),
    prefsWaitingHuman: text('Waiting for decision', '等待人工决策'),
    prefsFinalGate: text('Ready for final gate', '可以验收了'),
    prefsFailed: text('Run failed', '运行失败'),
    prefsPaused: text('Run paused', '运行已暂停'),
  };
}

function notificationChannelMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    channelNames: {
      webhook: text('Webhook', 'Webhook 回调'),
      desktop_toast: text('Desktop notification', '桌面通知'),
      terminal_bell: text('Terminal bell', '终端提示音'),
    },
    reasonText: {
      not_configured: text('Not configured', '未配置'),
      not_windows: text('Only available on Windows', '仅支持 Windows'),
      not_a_tty: text('No terminal attached', '未连接终端'),
      invalid_url: text('Invalid address', '地址无效'),
      delivery_failed: text('Delivery failed', '发送失败'),
      unresolved: text('Address could not be resolved', '无法解析地址'),
      toast_failed: text('The notification could not be shown', '通知无法显示'),
      bell_failed: text('The bell could not ring', '提示音无法播放'),
      failed: text('Failed', '失败'),
      skipped: text('Skipped', '已跳过'),
      unknown: text('Unknown reason', '原因未知'),
    },
  };
}

function settingsMessages(locale: Locale) {
  const text = textFor(locale);
  const guided = locale === 'en' ? GUIDED_M3_EN : GUIDED_M3_ZH;
  return {
    title: text('Settings', '设置'),
    preferences: text('Preferences', '偏好'),
    notifications: text('Notifications', '通知'),
    providers: text('AI tools and keys', 'AI 工具与密钥'),
    assistant: text('Assistant', '助手'),
    remote: text('Phone and remote', '手机与远程'),
    data: text('System', '系统'),
    project: text('Run policy', '运行策略'),
    roles: text('Roles and lineups', '角色与阵容'),
    navDevice: text('This computer', '这台电脑'),
    navProject: text('Current project', '当前项目'),
    intros: {
      preferences: text('These only affect this browser on this computer and apply at once.', '只影响这台电脑上的这个浏览器，改了立即生效。'),
      providers: text('The command-line tools and keys your runs use.', '施工要用的命令行工具和密钥，都在这里准备。'),
      assistant: text('Which model the assistant uses, what it is called and how it talks.', '助手用哪个模型、叫什么、怎么说话。'),
      remote: text('Follow progress and answer requests from your phone. By default only this computer can open Studio.', '用手机看进度、处理待办。默认只有这台电脑能打开 Studio。'),
      data: text('How Studio starts, imported cases and version details.', 'Studio 怎么启动、导入过的案例和版本信息。'),
      project: text('Saved to .baton/baton.toml in this project and used by every later run. You can still change them for a single launch.', '保存在本项目的 .baton/baton.toml，以后每次施工都照此执行，开始施工时还能单独改。'),
      roles: text('Which model each role uses. Save combinations you like as lineups.', '每个角色用哪个模型。常用的搭配可以存成阵容。'),
      notifications: text('What to alert you about, and how.', '哪些事要提醒你，用什么方式提醒。'),
    },
    search: {
      placeholder: text('Search settings', '搜索设置'),
      results: text('Search results', '搜索结果'),
      none: text('No matching setting.', '没有找到这项设置。'),
    },
    saveBar: {
      label: text('Unsaved changes', '未保存的改动'),
      dirty: text('You have unsaved changes.', '有改动还没保存。'),
      leaving: text('Save your changes before leaving?', '离开前要保存这些改动吗？'),
      blocked: text('Fix the fields marked in red first.', '先改好标红的项。'),
      save: text('Save', '保存'),
      discard: text('Discard', '放弃'),
      saving: text('Saving...', '保存中…'),
      saveAndLeave: text('Save and leave', '保存并离开'),
      discardAndLeave: text('Leave without saving', '不保存，直接离开'),
      stay: text('Stay', '留在这里'),
    },
    runningNotice: text('Changes take effect at the next launch.', '修改将在下次开始施工时生效'),
    device: text('This device only', '仅此设备'),
    projectDefault: guided.launch.projectDefault,
    theme: text('Theme', '主题'),
    dark: text('Dark', '深色'),
    light: text('Light', '浅色'),
    language: text('Language', '语言'),
    motion: text('Motion', '动效'),
    expression: {
      title: text('Sign-off summary style', '验收摘要风格'),
      reset: text('Restore defaults', '恢复默认'),
      tone: {
        title: text('Tone', '汇报口吻'),
        help: text('Choose how the sign-off summary addresses you.', '调整汇报进度时的语气。'),
        options: {
          direct: text('Direct (default)', '干脆直接（默认）'),
          friendly: text('Warm and guiding', '温和引导'),
          strict: text('Strict review', '严谨评审'),
        },
      },
      clarity: {
        title: text('Technical detail', '技术细节'),
        help: text('Choose how much technical detail the sign-off summary shows.', '控制摘要中展示的文件名、编号与命令等技术信息。'),
        options: {
          plain: text('Simple (plain language)', '简单（通俗易懂）'),
          balanced: text('Balanced (with key files)', '适中（带关键文件名）'),
          technical: text('Technical (IDs and commands)', '专业（显示编号与命令）'),
        },
      },
      structure: {
        title: text('Layout', '排版方式'),
        help: text('Choose how completed and pending items are laid out in the summary.', '控制已完成与待核对事项的呈现结构。'),
        options: {
          bullets: text('Concise list (default)', '精简清单（默认）'),
          compact: text('Compact paragraph', '紧凑段落'),
          detailed: text('Detailed sections', '展开分节详情'),
        },
      },
    },
    system: text('Follow system', '跟随系统'),
    full: text('Always on', '始终开启'),
    reduced: text('Reduce motion', '减少动效'),
    lens: text('Term Lens', '术语透镜'),
    resetWords: text('Reset', '重置'),
    knownWordsHelp: text('This browser keeps the words you know in', '已标记为认识的术语保存在浏览器的'),
    knownWordsMarked: text('Terms you mark as known in an explanation are no longer marked; reset to mark them again.', '标为「我认识」的术语将不再高亮，重置后恢复。'),
    browserStorage: text('local storage', '本地存储'),
    ...notificationSettingsMessages(locale),
    env: text('API keys', 'API 密钥'),
    envHelp: text('Only tools that call a model with an API key need one; tools you sign in to on the command line do not. Saved keys stay on this computer and their values are never shown.', '仅使用 API 密钥的工具需要填写，命令行登录的工具无需填写。密钥只保存在本机，不显示明文。'),
    set: text('Set', '已设置'),
    unset: text('Not set', '未设置'),
    doctor: text('Health check', '连通性自检'),
    doctorOk: text('Check passed', '检查通过'),
    doctorFailed: text('Check failed', '检查失败'),
    cases: text('Imported cases', '已导入的案例'),
    emptyCases: text('No imported cases. Cases you import in the Lab appear here.', '暂无已导入案例，在「实验室」导入后将显示于此。'),
    remove: text('Remove', '移除'),
    version: text('Version', '版本'),
    connection: text('Mode', '运行模式'),
    workspace: text('Workspace', '工作区'),
    localOnly: text('Connect to a local workspace to use these controls.', '连接本地工作区后可用。'),
    saveCurrent: text('Save current lineup', '保存当前阵容'),
    saveDefaults: text('Save project roles as a lineup', '将项目角色保存为阵容'),
    noProfiles: text('No saved lineups. Save the current role and model setup as a lineup to apply it in one click when you launch.', '暂无已保存阵容。可将当前角色模型配置存为阵容，启动时一键应用。'),
    unknown: text('Unknown', '未知'),
    working: text('Working...', '处理中…'),
    on: text('On', '已开启'),
    off: text('Off', '已关闭'),
    layout: {
      appearance: text('Appearance', '外观'), sound: text('Sound', '声音'), reading: text('Reading aids', '阅读辅助'),
      themeHelp: text('Light or dark interface.', '浅色或深色界面。'),
      languageHelp: text('The language of Studio and of the summaries it writes.', '界面和验收摘要使用的语言。'),
      motionHelp: text('Follow the system setting, keep full animations on, or turn most animations off.', '控制界面过渡与动画效果。'),
      soundHelp: text('Plays a sound when a run needs you or finishes, and when you switch between light and dark.', '在任务等待处理、运行结束或切换主题时播放提示音。'),
      typewriterHelp: text('Assistant and brainstorm replies appear as if typed.', '助手和头脑风暴的回复逐字显示。'),
      lensHelp: text('Mark technical terms and explain them when you point at them.', '标出专业术语，指向时显示解释。'),
      knownWords: text('Words you know', '已认识的词'),
      notificationsHelp: text('Shows a system notification when a run needs you or finishes (Studio must stay open).', '运行需要人工处理或结束时弹出系统通知（需保持 Studio 页面打开）。'),
      browserNotifications: text('Run alert pop-ups', '运行提醒弹窗'),
      browserNotificationsAsk: text('Turning this on asks the browser for permission.', '打开后浏览器会询问是否允许通知。'),
      browserNotificationsOff: text('Pop-ups are paused in this browser. Turn this back on to resume; the browser permission is not revoked.', '已暂停本浏览器通知弹窗，重新开启即可恢复（不影响已授予的系统权限）。'),
      browserPermission: text('Browser permission', '浏览器权限'),
      channelsHelp: text('The engine sends these on run events, without a browser: webhook, Windows desktop notification and terminal bell. Configure them in the repository baton.toml; this only sends a test.', '由引擎直接触发（不依赖浏览器），支持 Webhook、Windows 桌面通知和终端响铃。在 baton.toml 中配置，此处仅用于测试。'),
      runTestAgain: text('Test again', '重新测试'),
      runTest: text('Send test', '发送测试'),
      check: text('Check', '自检'),
      scanGroup: text('Scan and quota', '扫描与额度'),
      budgetHelp: text('Whether automatic model and effort choices lean toward cost or quality.', '自动选择模型与思考强度时的成本与质量偏好。'),
      doctorHelp: text('Checks that each tool configured in baton.toml starts and is signed in.', '检查 baton.toml 中配置的各工具是否可正常启动并已登录。'),
      doctorItem: text('baton.toml entry: {name}', 'baton.toml 配置项：{name}'),
      testResult: text('Test result', '测试结果'),
      runPolicy: text('Budget and approvals', '预算与审批'),
      modelList: text('Model list', '模型清单'),
      modelListHelp: text('Refresh it when a provider releases a new model.', '服务商出了新模型，点一下就能选到。'),
      rolesAndModels: text('Roles and models', '角色与模型'), diagnosis: guided.diagnosis.title,
      projectNote: text('Saved to .baton/baton.toml in this repository and used by later runs.', '保存到本仓库的 .baton/baton.toml，后续运行都会使用。'),
      role: text('Role', '角色'),
      limitsSummaryNone: text('No limits', '未设上限'),
      limitsEdit: text('Edit limits', '修改上限'),
      deviceData: text('This device', '本机'),
      lineups: text('Saved lineups', '已保存的阵容'), pricing: text('Model pricing', '模型单价'),
      pricingHelp: text('Price per million tokens, used only for Studio cost estimates; it does not change what providers charge.', '每百万 Token 单价，只用于 Studio 估算费用，不影响各家实际计费。'),
      costEstimates: text('Cost estimates', '费用估算'),
      autoTeam: text('Auto-assemble panel specialists', '专家会诊自动组队'),
      autoTeamHelp: text('When on, each expert panel picks its specialists for you (you can still adjust them that time); when off, your last hand-picked specialists are reused.', '开启后自动推荐专家阵容（发起时仍可调整），关闭则沿用上次手动配置。'),
      pricingOpen: text('View and edit', '查看与编辑'),
      about: text('About', '关于'),
      loading: text('Loading...', '加载中…'),
      loadFailed: text('Could not load these settings.', '读取失败。'),
      retry: text('Retry', '重试'),
      saved: text('Saved', '已保存'),
      lineupNameTaken: text('Another lineup now uses this name, so it cannot be brought back. Delete that one first.', '已经有同名的阵容，没法恢复。先删掉那一个再撤销。'),
      lineupDeleted: (name: string) => locale === 'en' ? `Deleted "${name}"` : `已删除「${name}」`,
      undo: text('Undo', '撤销'),
    },
    ...notificationChannelMessages(locale),
    effortNames: {
      minimal: text('Minimal', '极低'),
      low: text('Low', '低'),
      medium: text('Medium', '中'),
      high: text('High', '高'),
      xhigh: text('XHigh', '超高'),
      max: text('Max', '最高'),
      ultra: text('Ultra', '极致'),
    },
    regression: {
      title: text('Developer options', '开发选项'),
      foldTitle: text('For working on VibeBaton itself', '开发 VibeBaton 时才用到'),
      foldHelp: text('Leave these alone if you only use Studio.', '只是使用 Studio 的话，不用管这里。'),
      label: text('Speed up Python tests', '加速 Python 测试'),
      version: text('Local version', '本地版本'),
      fingerprint: text('Build ID', '运行标识'),
      passed: text('Startup checks passed', '启动自检通过'),
      unverified: text('Unverified', '未验证'),
      protections: text('Planning, dispatch, test discovery and receipt verification', '计划生成 · 执行调度 · 测试发现 · 回执核对'),
      verify: text('Start Studio from its desktop shortcut to verify the local version and all four protections.', '请从桌面快捷方式启动 Studio，核验本地版本和四层防护。'),
      windows: text('On by default. VibeBaton full and targeted tests prefer WSL2; Windows-required tests and Linux-skipped supplemental checks run locally on Windows. If WSL2 preflight is unavailable, the reason and Windows fallback are stated before testing.', '默认开启。VibeBaton 的全量和定向测试优先使用 WSL2；Windows 必须项和 Linux 跳过项的补测在 Windows 本机执行。WSL2 预检不可用时，会在测试前说明原因并改用 Windows。'),
      off: text('Full and targeted VibeBaton tests run on Windows. Turn this on to prefer WSL2 when available.', 'VibeBaton 的全量和定向测试都在 Windows 运行。开启后优先使用 WSL2；WSL2 不可用时改用 Windows。'),
      linux: text('Linux runs VibeBaton tests natively in parallel. Acceleration stays on and cannot be turned off.', 'Linux 原生并行运行 VibeBaton 测试；加速始终开启，无法关闭。'),
      other: text('This system runs tests in parallel by default.', '当前系统默认使用原生并行测试。'),
      next: text('Commands stay unchanged. Applies to the next run, which shows the actual test platform and any fallback reason in its output and gate log; runs already in progress are not switched.', '命令保持不变。设置对下次运行生效，命令输出和 Studio 门禁日志会显示实际测试平台及回退原因；正在运行的测试不会被切换。'),
      loadFailed: text('Could not load the acceleration setting.', '无法读取加速设置。'),
      saveFailed: text('Could not save the acceleration setting.', '无法保存加速设置。'),
      saved: text('Acceleration setting saved', '加速设置已保存'),
    },
    ptyQuota: {
      label: text('Probe CLI terminal quota', '启动 CLI 终端额度探测'),
      help: text('Reads remaining Claude and Codex quota from a background terminal.', '在后台终端读取 Claude 和 Codex 的剩余额度。'),
      auto: text('Auto probe', '自动探测'),
      autoHelp: text('Probes again when the quota panel opens after the interval.', '超过间隔后打开额度面板时自动探测。'),
      interval: text('Probe interval', '探测间隔'),
      intervalHelp: text('1 to 1440', '1 到 1440'),
      save: text('Save', '保存'),
      invalid: text('Enter a whole number from 1 to 1440.', '请输入 1 到 1440 之间的整数。'),
      minutes: text('min', '分钟'),
      saved: text('Quota probe setting saved', '额度探测设置已保存'),
      saveFailed: text('Could not save the quota probe setting.', '无法保存额度探测设置。'),
      loadFailed: text('Could not load the quota probe setting.', '无法读取额度探测设置。'),
    },
    cliScanCache: {
      label: text('Reuse the CLI scan for (minutes)', '扫描结果保留时长（分钟）'),
      help: text('Checking the coding tools on this computer takes a few seconds, so a recent result is reused for this long. 0 checks every time; Rescan always checks again.', '在此时间内复用上次扫描结果以加快加载。填 0 则每次重新检查，也可随时手动「重新扫描」。'),
      save: text('Save', '保存'),
      saved: text('CLI scan setting saved', '扫描设置已保存'),
      invalid: text('Enter a whole number from 0 to 1440.', '请输入 0 到 1440 之间的整数。'),
      loadFailed: text('The CLI scan setting could not be read.', '无法读取扫描设置。'),
    },
    providerCards: {
      statusUsable: text('Ready to use', '可以使用'),
      statusViaApi: text('Usable through the API', '可通过 API 使用'),
      statusUnverified: text('Sign-in not verified', '登录未核实'),
      statusKeySet: text('Key set, not checked', '已填密钥，还没自检'),
      statusKeyMissing: text('Key missing', '缺少密钥'),
      statusNeedsLogin: text('Sign-in needed', '需要登录'),
      statusMissing: text('Not installed', '未安装'),
      statusChecking: text('Scanning...', '检测中…'),
      statusTesting: text('Running the check...', '正在自检…'),
      statusFailed: text('Check failed', '自检没通过'),
      statusUntested: text('Not checked yet', '还没自检'),
      statusUnknown: text('Unknown', '状态未知'),
      hintUnverified: text('Installed. Run Check to confirm it works.', '已安装，点「自检」确认能不能用。'),
      hintUnverifiedNoCheck: text('Installed. A sign-in problem would only show on the first call.', '已安装，登录是否有效要到首次调用时才知道。'),
      hintViaApi: text('The command-line tool is not ready, so models run on the API key.', '命令行工具还不能用，目前走 API 密钥。'),
      hintKeySet: text('Run Check to confirm the key works.', '点「自检」确认密钥能用。'),
      hintKeyMissing: text('Set a key to use it.', '设置密钥后可用。'),
      hintFailed: text('Make sure the tool starts, is signed in and has network access, then check again.', '确认工具能启动、已登录、网络正常，再试一次。'),
      details: text('Keys, channels and models', '密钥、接入方式和模型'),
      cliReady: text('CLI: Ready', 'CLI：已就绪'),
      cliNeedsSetup: text('CLI: Needs setup', 'CLI：待配置'),
      cliChecking: text('CLI: Checking', 'CLI：检测中'),
      httpReady: text('HTTP: Ready', 'HTTP：已就绪'),
      httpUnset: text('HTTP: Not set', 'HTTP：未配置'),
      httpUnknown: text('HTTP: Unknown', 'HTTP：未知'),
      channelCli: text('CLI channel', '命令行接入'),
      channelHttp: text('HTTP channel', 'HTTP 接入'),
      healthVerified: text('Health: Verified', '连通：已核实'),
      healthUnchecked: text('Health: Unchecked', '连通：待核实'),
      healthOffline: text('Health: Unavailable', '连通：未就绪'),
      apiKeyLabel: text('API key', 'API 密钥'),
      keyFromEnv: text('Environment', '环境变量'),
      keySaved: text('Saved', '已保存'),
      keyNotSet: text('Not set', '未设置'),
      manageKey: text('Set the key', '去设置密钥'),
      notInstalled: (count: number) => locale === 'en' ? `Not installed (${count})` : `未安装的工具（${count}）`,
      closeKeyPopover: text('Close', '收起'),
      modelsCount: (count: number) =>
        locale === 'en' ? `${count} ${count === 1 ? 'model' : 'models'}` : `${count} 个模型`,
      contextSummary: (range: string) =>
        locale === 'en' ? `Context ${range}` : `上下文 ${range}`,
      contextUnknown: text('Window unknown', '窗口未知'),
      viewModels: text('Models', '查看模型'),
      noModels: text('No models in this channel', '这种接入方式暂无模型'),
      modelsPopoverTitle: (channel: string) =>
        locale === 'en' ? `Models on ${channel}` : `${channel} 可用模型`,
    },
    diagnosis: diagnosisSettingsMessages(locale),
    desktop: {
      title: text('Desktop & Server', '桌面启动与服务'),
      showConsoleLabel: text('Show console window on launch', '启动时显示控制台窗口'),
      showConsoleHelp: text('Open a terminal window with server logs when starting Studio from the desktop. Applies on next launch.', '开启后，从桌面启动 Studio 时弹出命令行窗口查看日志，下次启动生效'),
      consoleSaved: text('Startup setting saved', '启动设置已保存'),
      restartLabel: text('Restart Studio', '重启 Studio'),
      restartHelp: text('Rebuild frontend assets if needed and restart the local server without interrupting running tasks.', '按需重建前端并重启本地服务，不影响后台施工任务'),
      restartButton: text('Restart Studio', '重启 Studio'),
      restartConfirmTitle: text('Restart Studio?', '确认重启 Studio？'),
      restartConfirmBody: text('This restarts the local Studio server and reloads the page. Background execution continues uninterrupted.', '将重启本地服务并刷新页面，正在执行的后台施工任务不受影响。'),
      restartConfirmAction: text('Restart', '确认重启'),
      restartCancel: text('Cancel', '取消'),
      restartingTitle: text('Restarting Studio...', '正在重启 Studio…'),
      restartingHint: text('The page will reload automatically once ready.', '服务就绪后将自动刷新页面'),
      restartFailed: text('Failed to restart Studio', '重启请求失败'),
    },
  };
}

const SETTINGS_EN = settingsMessages('en');
const SETTINGS_ZH: StringShape<typeof SETTINGS_EN> = settingsMessages('zh');

function paletteMessages(locale: Locale) {
  const text = textFor(locale);
  const settings = locale === 'en' ? SETTINGS_EN : SETTINGS_ZH;
  const separator = text(': ', '：');
  return {
    open: text('Command palette', '命令面板'),
    placeholder: text('Search places, runs, switches or terms', '搜索页面、运行、开关或术语'),
    results: text('Results', '结果'),
    empty: text('Nothing matches.', '没有匹配项。'),
    groups: {
      inbox: text('Waiting for you', '待处理'),
      navigation: text('Go to', '前往'),
      switches: text('Switches', '开关'),
      runs: text('Recent runs', '最近运行'),
      terms: text('Glossary terms', '术语'),
      settings: text('Settings', '设置项'),
    },
    commands: {
      'nav.blueprint': text('Blueprint', '蓝图'),
      'nav.build': text('Build', '施工'),
      'nav.signoff': text('Sign-Off', '验收'),
      'nav.lab': text('Workflow Lab', '工作流实验室'),
      'nav.workbench': text('Back to workbench', '返回工作台'),
      'settings.preferences': `${settings.title}${separator}${settings.preferences}`,
      'settings.notifications': `${settings.title}${separator}${settings.notifications}`,
      'settings.providers': `${settings.title}${separator}${settings.providers}`,
      'settings.assistant': `${settings.title}${separator}${text('Assistant', '助手')}`,
      'settings.project': `${settings.title}${separator}${settings.project}`,
      'settings.data': `${settings.title}${separator}${settings.data}`,
      'settings.remote': `${settings.title}${separator}${settings.remote}`,
      'settings.roles': `${settings.title}${separator}${settings.roles}`,
      'dock.timeline': text('Dock: Timeline', '底栏：时间线'),
      'dock.terminal': text('Dock: Model calls', '底栏：模型调用'),
      'dock.gates': text('Dock: Gates', '底栏：门禁'),
      'dock.relay': text('Dock: Relay', '底栏：接力泳道'),
      'nav.glossary': text('Glossary', '术语表'),
      'nav.briefing': text('Activity since you left', '离开期间的动态'),
    },
  };
}

const PALETTE_EN = paletteMessages('en');
const PALETTE_ZH: StringShape<typeof PALETTE_EN> = paletteMessages('zh');

/** A milestone or task of the sign-off diff with its title, or the ID alone when it has no title. English stays ASCII. */
const planItemEn = (id: string, title: string): string => (title ? `${id} - ${title}` : `${id}`);
const planItemZh = (id: string, title: string): string => (title ? `${id} · ${title}` : `${id}`);

const NODE_STATES_EN: Partial<Record<ExecutionState, string>> = {
  active: 'RUN',
  retrying: 'RETRY',
  escalated: 'ESC',
  passed: 'OK',
  failed: 'FAIL',
};

const TUTORIAL_CHAPTERS_EN: readonly {
  title: string;
  summary: string;
  points: readonly string[];
}[] = [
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
];

const LEGEND_TIERS_EN: readonly { key: string; name: string; desc: string }[] = [
  { key: 'L0', name: 'L0 - brainstorm & Sign-Off', desc: 'Interactive specification alignment and final human gate.' },
  { key: 'L1', name: 'L1 - planner & milestone gate', desc: 'Decomposes RFC into a milestone DAG and audits final delivery.' },
  { key: 'L2', name: 'L2 - critical & micro review', desc: 'Handles core architecture tasks, escalations, and per-task code review.' },
  { key: 'L3', name: 'L3 - parallel bulk workers', desc: 'Runs high-concurrency routine implementation tasks via OpenCode Go.' },
  { key: 'GATE', name: 'Mechanical gate', desc: 'Runs deterministic unit tests & lint checks before spending review quota.' },
  { key: 'MERGE', name: 'Milestone merge', desc: 'Verifies file whitelists and squash-merges completed worktrees.' },
];

const LEGEND_EDGES_EN: readonly { tone: 'normal' | 'retry' | 'escalate'; name: string; desc: string }[] = [
  { tone: 'normal', name: 'Forward / pass', desc: 'Normal forward handoff (labeled pass or approve; blue pulse while active, neutral once traversed).' },
  { tone: 'retry', name: 'Self-heal / minor fix', desc: 'Sent back for rework when a check fails or review rejects (labeled fail, reject, or minor_fix); the Max loops set on the retry edge itself caps the rounds; if the edge has none, the setting on a node in the loop applies.' },
  { tone: 'escalate', name: 'Circuit-breaker escalate', desc: 'Escalation handoff path (labeled escalate) handing stuck L3 tasks to L2 specialists.' },
];

const SHORTCUTS_EN: readonly { keys: string; desc: string }[] = [
  { keys: 'Space', desc: 'Play or pause simulation playback' },
  { keys: 'Left / Right', desc: 'Step backward or forward one frame' },
  { keys: 'Delete / Backspace', desc: 'Remove selected canvas node or edge' },
  { keys: 'Ctrl / Cmd + K', desc: 'Open the command palette to search pages and actions (anywhere)' },
  { keys: 'Alt + T', desc: 'Toggle Term Lens (anywhere)' },
];

const GUIDED_STEPS_EN: readonly { title: string; hint: string }[] = [
  { title: 'Blueprint', hint: 'Describe what you want to build and shape the plan with the architect model.' },
  { title: 'Build', hint: 'Watch the models plan, write, test, and review each task.' },
  { title: 'Sign-Off', hint: 'Review the result and decide whether it lands on your main branch.' },
];

function runLimitMessages(locale: Locale) {
  const text = textFor(locale);
  const unit = (n: number) => n === 1 ? 'invocation' : 'invocations';
  const countInvocations = (n: number) => text(`${n} ${unit(n)}`, `${n} 次调用`);
  return {
    title: text('Run limits', '运行上限'),
    none: text('No limits', '不设上限'),
    unavailable: text('Could not read the project run limits.', '无法读取项目运行上限。'),
    description: text(
      'A run pauses and waits for you when it reaches a limit. Changes apply the next time a run starts or resumes.',
      '运行触及上限时将自动暂停并等待人工处理，修改将在下次启动或恢复运行时生效。',
    ),
    fields: {
      max_invocations: text('Model invocations', '模型调用次数'),
      max_model_minutes: text('Model working minutes', '模型工作分钟数'),
      max_reported_cost_usd: text('Reported cost limit (USD)', '已上报费用上限（美元）'),
    } satisfies Record<'max_invocations' | 'max_model_minutes' | 'max_reported_cost_usd', string>,
    costHint: text(
      '0 or empty means no limit. Only cost that models report is counted; an invocation that reports no cost adds nothing.',
      '填 0 或留空表示不设上限。费用仅统计模型主动上报的部分。',
    ),
    save: text('Save run limits', '保存运行上限'),
    saved: text('Run limits saved.', '运行上限已保存。'),
    invalidWhole: (field: string) => text(`${field} must be a whole number, 0 or more.`, `${field}必须是不小于 0 的整数。`),
    invalidNumber: (field: string) => text(`${field} must be a number, 0 or more.`, `${field}必须是不小于 0 的数字。`),
    value: {
      max_invocations: countInvocations,
      max_model_minutes: (n: string) => text(`${n} model min`, `${n} 分钟模型工作时间`),
      max_reported_cost_usd: (usd: string) => text(`${usd} reported cost`, `${usd} 已上报费用`),
    },
    usage: {
      max_invocations: (used: string, max: string) => text(`${used} of ${max} invocations`, `已用 ${used} / ${max} 次调用`),
      max_model_minutes: (used: string, max: string) => text(`${used} of ${max} model minutes`, `已用 ${used} / ${max} 分钟模型工作时间`),
      max_reported_cost_usd: (used: string, max: string) => text(`${used} of ${max} reported cost`, `已上报费用 ${used} / ${max}`),
    },
    unreported: (n: number) => countInvocations(n) + text(' without reported cost', '未上报费用'),
    badge: text('Limit reached', '触及上限'),
    pause: {
      max_invocations: (used: string, max: string) => text(
        `Paused at the invocation limit: ${used} of ${max} invocations used.`,
        `已触及调用次数上限并暂停：已用 ${used} / ${max} 次调用。`,
      ),
      max_model_minutes: (used: string, max: string) => text(
        `Paused at the model time limit: ${used} of ${max} model minutes used.`,
        `已触及模型工作时间上限并暂停：已用 ${used} / ${max} 分钟。`,
      ),
      max_reported_cost_usd: (used: string, max: string) => text(
        `Paused at the reported cost limit: ${used} of ${max} reported cost used.`,
        `已触及已上报费用上限并暂停：已上报 ${used}，上限 ${max}。`,
      ),
    },
    resume: {
      max_invocations: (n: number) => text(`Resume and allow ${n} more ${unit(n)}`, `继续运行并再允许 ${n} 次调用`),
      max_model_minutes: (n: string) => text(`Resume and allow ${n} more model minutes`, `继续运行并再允许 ${n} 分钟模型工作时间`),
      max_reported_cost_usd: (usd: string) => text(`Resume and allow ${usd} more reported cost`, `继续运行并再允许 ${usd} 已上报费用`),
    },
    resumeRemoved: text('Resume (limit removed)', '继续运行（该上限已移除）'),
  };
}

function signOffSummaryMessages(locale: Locale) {
  const text = textFor(locale);
  const detail = locale === 'en' ? GUIDED_M3_EN.signOff : GUIDED_M3_ZH.signOff;
  return {
    title: text('Final Sign-Off', '最终验收'),
    testsPassed: text('All tasks completed', '全部任务已完成'),
    testsSummary: (passed: number, total: number) => text(`${passed}/${total} tasks completed`, `${passed}/${total} 个任务已完成`),
    changedFiles: text('Changed files', '改动的文件'),
    battleReport: text('Open Battle Report', '打开战报'),
    approve: text('Approve & merge', '批准并合并'),
    approveInto: (branch: string) => text(`Approve & merge into ${branch}`, `批准并合并到 ${branch}`),
    revise: text('Request changes', '要求修改'),
    reviseNote: text('Write what should change (required)', '填写修改意见（必填）'),
    reviseHint: text(
      'Submitting marks this run as superseded and returns to the blueprint with your note filled in; adjust the spec there, then launch again.',
      '提交后将附带修改意见返回蓝图，调整规格后重新启动。',
    ),
    reviseSubmit: text('Send back to blueprint', '退回蓝图修改'),
    rollback: text('Roll back', '回滚'),
    working: text('Processing...', '正在处理…'),
    /** The bar that stays at the bottom of the page: what is still open, what approving does, and the actions. */
    bar: {
      label: text('Sign-off actions', '验收操作'),
      criteria: (passed: number, failed: number, pending: number) => locale === 'en'
        ? `Acceptance criteria: ${[`${passed} passed`, `${failed} failed`, ...(pending ? [`${pending} for you to check`] : [])].join(', ')}`
        : `验收条件：${[`${passed} 条通过`, `${failed} 条未通过`, ...(pending ? [`${pending} 条要你核对`] : [])].join('，')}`,
      failed: (count: number) => text(`${count} ${count === 1 ? 'criterion' : 'criteria'} failed`, `${count} 条验收条件未通过`),
      pending: (count: number) => text(
        `${count} ${count === 1 ? 'criterion' : 'criteria'} still for you to check`, `还有 ${count} 条验收条件要你核对`),
      allPassed: (count: number) => text(
        count === 1 ? 'The acceptance criterion passed' : `All ${count} acceptance criteria passed`, `${count} 条验收条件都已通过`),
      noCriteria: text('No numbered criteria to compare with, so check the changes yourself', '没有编号的验收条件，请自己核对改动'),
      gateFailed: text('A run-level gate failed', '有运行级门禁未通过'),
      noGateFailed: text('No gate failed', '没有门禁失败'),
      impact: (files: number, branch: string | null) => text(
        `Approving merges ${files} changed ${files === 1 ? 'file' : 'files'} into ${branch ?? 'the base branch'}`,
        `批准后，${files} 个文件的改动会合并到 ${branch ?? '基准分支'}`),
      archived: text('Archived runs cannot be approved', '已归档的运行不能批准'),
      loading: text('Reading the run...', '正在读取运行信息…'),
      notReady: (status: string) => text(`Status is "${status}", so it cannot be approved now`, `当前状态是「${status}」，暂时不能批准`),
      technical: text('Technical details and revision history', '技术细节与修订历史'),
      undo: text('Undo in revision history', '到修订历史中撤销'),
    },
    rollbackHint: text('Available after approval while no newer commits land on your main branch.', '合并后可用，主分支产生新提交后将锁定。'),
    rollbackConfirm: text(
      'Roll back this merge? Your main branch returns to where it was before approval. Click Roll Back again to confirm, or press Esc to cancel.',
      '确定回滚本次合并？主分支将恢复至批准前状态。再次点击「回滚」确认，按 Esc 取消。',
    ),
    done: text(
      'Merged into your main branch. You can roll back while no newer commits land on it; the backup tag from run start stays as a recovery point.',
      '已合并到主分支。在主分支有新提交前可随时回滚，初始备份标签也将保留。',
    ),
    revisedDone: text('Sent back with your notes. The run is paused until you resume it.', '已附意见退回，运行已暂停。'),
    rolledBackDone: text('Rolled back. Your main branch is back where it was before approval.', '已回滚，主分支已恢复到批准前的状态。'),
    kpiTests: text('Tasks completed', '完成的任务'),
    kpiFiles: detail.changedFiles,
    kpiCost: text('Total spend', '本次总花费'),
    kpiHumanInterventions: text('Human interventions', '人工介入'),
    interventionDecision: text('decisions', '决策'),
    interventionFailureAction: text('failure actions', '失败处置'),
    interventionRunControl: text('run control', '运行控制'),
    interventionOutcome: text('rework or rollbacks', '返工/回滚'),
    interventionPolicy: text('policy changes', '策略修改'),
    interventionScopeExtension: text('scope extensions', '放宽文件范围'),
    interventionRequiredSignoffs: (count: number) => text(
      `plus ${count} required ${count === 1 ? 'sign-off' : 'sign-offs'}`,
      `另有验收 ${count} 次`,
    ),
    interventionNone: text('fully unattended', '全程无人值守'),
    interventionExcludesNote: text('Excludes files edited or Git commands run outside Studio', '不含在 Studio 外手动改文件或操作 Git'),
    workspaceLocation: text('Project folder', '项目文件夹'),
    openFolder: text('Open folder', '打开项目文件夹'),
    openFile: text('Open', '打开'),
    revealFile: text('Locate', '定位目录'),
    openFailed: text('Could not open this path locally.', '本地无法打开该路径，请确认文件是否仍存在。'),
    deliverablesTitle: text('What was built', '最终交付成果'),
    deliverablesEmpty: text('No task deliverables reported yet.', '暂未上报细分任务成果。'),
    originalRecords: text('Original records', '原始记录'),
    sectionVerdict: text('Verdict', '结论'),
    sectionEvidence: text('Evidence', '证据'),
    sectionChanges: text('Changes', '变更'),
    viewDetail: text('View', '查看'),
    battleReportInline: text('Battle Report', '战报摘要'),
    battleReportLoading: text('Loading battle report...', '正在加载战报……'),
    battleReportFailed: text('Could not load inline battle report.', '在线战报加载失败，可点击右上角「打开战报」查看。'),
    copyReport: text('Copy report', '复制战报'),
    copiedReport: detail.dirtyWorktree.copied,
  };
}

function unattendedMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    create: text('New project', '新建项目'),
    createHint: text(
      'Enter an absolute path outside any Git repository. The folder must be empty or new.',
      '请输入 Git 仓库外的绝对路径。文件夹须为空或尚未创建。',
    ),
    title: text('Unattended mode', '无人值守'),
    description: text(
      'Automatically retry temporary failures, add related tests to scope or extend a timed-out check. You still confirm launch and merge.',
      '遇到临时故障时自动重试，必要时将相关测试加入修改范围或延长已超时的检查。开始施工和合并仍需你确认。',
    ),
    needsUnattended: text('Turn on Unattended first.', '先打开「无人值守」才能改。'),
    confirmNodeBudget: text('Ask when a node runs out of repair attempts', '多次返工确认'),
    notSaved: text('Run started, but the preference for future limits could not be saved.', '已开始施工，未能保存下次使用推荐值的偏好。'),
    useRecommended: text('Use recommended limits from now on', '以后按推荐值执行'),
    limits: text('Phase limits', '本期上限'),
    rework: text('Rework attempts', '返工次数'),
    reported_cost_usd: text('Reported cost (USD)', '已报费用（美元）'),
    warn: text('Warn at', '提醒线'),
    stop: text('Pause at', '停车线'),
    remaining: text('Remaining', '剩余量'),
    warnOnly: text('Reminder only', '只提醒，不停车'),
    historyCoverage: text('Past calls with reported costs', '历史计费覆盖率'),
    coverage: text('Calls with reported costs this phase', '本期计费覆盖率'),
    costHint: text('Only costs reported by models count toward the limit.', '费用只统计模型报告的部分。'),
    UNATTENDED_PREVIEW_CHANGED: text(
      'Recommendations or settings changed. Review the updated limits and confirm launch again.',
      '推荐值或配置已变化，请核对最新上限并重新确认开始施工。',
    ),
    checklist: text('What happened during the run', '中途发生了什么'),
    addedPaths: text('Files added to scope', '新增到修改范围的文件'),
    test_modified: text('Test changed', '修改了测试文件'),
    test_deleted: text('Test deleted', '删除了测试文件'),
    verify_cmd: text('Verification command changed', '修改了验证命令'),
    config: text('Project configuration changed', '修改了项目配置'),
    out_of_scope: text('Change outside scope', '改动超出范围'),
    assertion_removed: text('Assertion removed', '删除了断言'),
    skip_added: text('Test skip added', '新增了跳过测试的设置'),
    unresolved: text('Unresolved issues', '仍未解决的事项'),
    outlier: text('Exclude this revision chain from recommendations as an outlier', '将整条修订链标为异常，不计入推荐'),
    change: (before: string, after: string) => text(
      `Before exclusion: ${before}. After exclusion: ${after}.`,
      `标记前为 ${before}，标记后为 ${after}。`,
    ),
    UNATTENDED_CHECKLIST_CHANGED: text(
      'The merge commit changed. Review the new checklist and sign off again.',
      '待合并的提交已变化，请查看新清单并重新验收。',
    ),
  };
}

function attentionMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    humanAttentionRequired: text('Human attention required', '需要人工处理'),
    waitingHuman: text('Human decision required', '等待人工裁决'),
    readyForFinalGate: text('Ready for final gate', '等待验收'),
    failed: text('Run failed', '运行失败'),
    paused: text('Run paused', '运行已暂停'),
    longCooldown: text('Provider quota cooldown', '服务商配额冷却中'),
    approve: text('Approve', '批准'),
    reject: text('Reject', '拒绝'),
    resume: text('Resume', '恢复运行'),
    viewBattleReport: text('View Battle Report', '查看战报'),
    enableDesktopAlerts: text('Enable desktop alerts', '启用桌面提醒'),
    notificationsEnabled: text('Desktop alerts enabled', '桌面提醒已启用'),
    notificationsBlocked: text('Desktop alerts blocked', '桌面提醒已被阻止'),
    dismiss: text('Dismiss', '关闭提醒'),
    rejectNotePlaceholder: text('Reason for rejection', '填写拒绝理由'),
    fallbackDetails: {
      waiting_human: text('The run is waiting for a human decision.', '运行正在等待人工裁决。'),
      ready_for_final_gate: text('All milestones passed and the run is ready for final review.', '全部里程碑已通过，等待验收。'),
      failed: text('The run stopped because of an error.', '运行因错误而停止。'),
      paused: text('The run is paused.', '运行当前处于暂停状态。'),
      long_cooldown: text('A task is waiting for its provider quota to recover.', '任务正在等待服务商配额恢复。'),
    } satisfies Record<AttentionCategory, string>,
    docTitlePrefix: text('[! ', '[⚠ 提醒 '),
    badges: {
      waiting_human: text('Human decision', '人工裁决'),
      ready_for_final_gate: text('Final gate', '验收'),
      failed: text('Failed', '失败'),
      paused: text('Paused', '暂停'),
      long_cooldown: text('Quota cooldown', '配额冷却'),
    } satisfies Record<AttentionCategory, string>,
  } satisfies Record<AttentionTitleKey, string> & Record<string, unknown>;
}

const ATTENTION = { en: attentionMessages('en'), zh: attentionMessages('zh') };

function decisionMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    title: text('Your decision is needed', '待人工决策'),
    submit: text('Submit decision', '提交决定'),
    submitApprove: ATTENTION[locale].approve,
    submitReject: text('Reject and pause the run', '拒绝并暂停运行'),
    submitting: text('Submitting...', '正在提交…'),
    noteLabel: text('Note for the team (optional)', '给模型的备注（可选）'),
    kindPlanAmendment: text('Scope conflict: task plan exceeds allowed files', '范围限制：任务需求超出允许修改的文件范围'),
    kindMergeConflict: text('Merge conflict needs review', '合并冲突：需要人工确认如何处理'),
    kindGeneral: text('Confirmation needed', '需要人工确认'),
    gatePassed: text('Gate passed', '门禁已通过'),
    gateFailed: text('Gate failed', '门禁未通过'),
    progressLabel: text('Reviewer summary', '评审小结'),
    blockerLabel: text('Where it is stuck', '阻塞原因'),
    allowedPathsLabel: text('Files this task is allowed to edit', '允许修改的文件范围'),
    suggestedFixLabel: text('Reviewer suggestion', '评审建议'),
    detailsToggle: (count: number) => text(`Issues the reviewer raised (${count})`, `评审指出的问题（${count} 项）`),
    exemptLead: (version: number) => text(
      `Under the new approval policy (version ${version}), these no longer need your approval one by one:`,
      `按新审批策略（版本 ${version}），以下卡点已自动放行，无需逐项批准：`,
    ),
    authExpired: {
      unknownTool: text('The provider', '该服务商'),
      login: (tool: string, command: string) => text(
        `${tool} login has expired: run \`${command}\` in a terminal, then continue`,
        `${tool} 登录已失效：请在终端运行 \`${command}\` 后点击「继续」`,
      ),
      apiKey: (tool: string, key: string) =>
        text(`${tool} login has expired: check ${key}, then continue`, `${tool} 登录已失效：请检查 ${key} 后点击「继续」`),
      relogin: (tool: string) => text(`${tool} login has expired: sign in again, then continue`, `${tool} 登录已失效：请重新登录后点击「继续」`),
      stillNotReady: text('Still not signed in', '仍未登录'),
    },
    gateEnvironmentError: {
      notice: (command: string, reason: string) => text(
        `The gate command ${command} could not start (${reason}). Fix the cause, then continue.`,
        `门禁命令 ${command} 启动失败（${reason}），请排除故障后点击「继续」。`,
      ),
    },
    /** The stop after planning that the launch option asks for; not an approval gate. */
    planSignoff: {
      title: text('Plan ready', '规划已完成'),
      hint: text(
        'Before the first task starts, you can open a task or milestone on the canvas to change its models. "Pause for now" pauses the run; resuming it later starts the build without asking again.',
        '开工前可在画布点击任务或里程碑调整模型，确认无误后即可开始施工。',
      ),
      approve: text('Confirm and start building', '确认并开始施工'),
      approveHint: text('Starts the first task with the current model settings.', '按当前模型设置开始第一个任务。'),
      reject: text('Pause for now', '先暂停'),
      rejectHint: text('The run pauses. Resuming it starts the build without asking again.', '运行会暂停。之后继续运行时直接开始施工，不再询问。'),
      effect: text('Start building with the current plan.', '按当前规划开始施工。'),
      /** The task panel's back button while this decision is open; it returns to the decision card. */
      back: text('Back to plan confirmation', '返回规划确认'),
    },
  };
}

function failureRecoveryMessages(locale: Locale) {
  const text = textFor(locale);
  const lineup = locale === 'en' ? GUIDED_M3_EN.lineup : GUIDED_M3_ZH.lineup;
  const invalidBase = text(
    'Current branch or base does not match the milestone branch. Switch back before handing back.',
    '当前分支或基准与里程碑分支不一致，请切回原里程碑分支后再交还。',
  );
  return {
    retryWithModel: text('Retry with another model', '换模型重试'),
    confirmTitle: text('Confirm retry with another model', '确认换模型重试'),
    modelLabel: lineup.model,
    effortLabel: lineup.effort,
    modelNoteLabel: text('Note for the model (optional)', '给模型的说明（可选）'),
    scopeNote: text('Only this retry uses the selected model; later tasks keep their assigned models.', '仅本次重试改用所选模型，后续任务保持原模型分工。'),
    submitRetry: text('Retry with this model', '用所选模型重试'),
    cancel: text('Cancel', '取消'),
    failedSuffix: text(' (failed)', '（上次失败）'),
    manualTakeover: text('Manual takeover', '人工接手'),
    noWorktreeHint: text(
      'No takeover worktree yet. Prepare one to edit and commit locally, then hand back to resume.',
      '尚未准备接手目录。创建后可在本地修改并提交，再交还继续运行。',
    ),
    prepare: text('Prepare worktree', '准备接手目录'),
    preparing: text('Preparing...', '准备中...'),
    worktreePath: text('Worktree path', '接手目录'),
    milestoneBranch: text('Milestone branch', '里程碑分支'),
    copy: text('Copy', '复制'),
    copied: text('Copied', '已复制'),
    status: {
      invalidBase,
      dirty: (count: number) => text(
        `${count} uncommitted ${count === 1 ? 'file' : 'files'} detected. Commit or discard changes before handing back.`,
        `检测到 ${count} 个未提交文件。请先提交或还原改动后再交还。`,
      ),
      ahead: (count: number) =>
        text(`${count} new ${count === 1 ? 'commit' : 'commits'} ready to hand back.`, `检测到 ${count} 个新提交，可以交还并继续运行。`),
      awaitingCommit: text(
        'Edit and commit in this worktree, then hand it back to resume from automated checks and milestone review.',
        '在该目录修改并提交（git commit）后点击「交还并继续」，将从自动检查和里程碑评审恢复运行。',
      ),
    },
    reviewNoteLabel: text('Note for milestone review (optional)', '给里程碑评审的说明（可选）'),
    refresh: text('Refresh status', '刷新状态'),
    handBack: text('Hand back & continue', '交还并继续'),
    errors: {
      WORKTREE_DIRTY: text(
        'The takeover worktree has uncommitted changes. Commit or discard them before continuing.',
        '接手目录有未提交的改动。请先提交或还原改动后再继续。',
      ),
      NO_HANDOFF_COMMIT: text('Commit your changes in the takeover worktree before handing it back.', '请在接手目录提交改动后再交还。'),
      INVALID_HANDOFF_BASE: invalidBase,
      RUN_NOT_FAILED: text('The run is no longer in a failed state. Refresh its status.', '当前运行已离开失败状态，请刷新状态。'),
      RUN_BUSY: text(
        'The run is busy or waiting for a decision. Check its status before trying again.',
        '当前运行正在处理任务或等待决策，请查看运行状态后再试。',
      ),
      HANDOFF_UNAVAILABLE: text('Manual takeover is unavailable for this run.', '当前运行无法人工接手。'),
      PROVIDER_NOT_READY: text(
        'The selected model provider is not ready. Choose another model or check its connection in Workspace.',
        '所选模型的服务商尚未就绪。请选择其他模型，或在「工作区」检查连接。',
      ),
      INVALID_INPUT: text('Check the input (notes are limited to 4,000 characters) and try again.', '输入参数无效（说明最多 4,000 字），请检查后再试。'),
    },
  };
}

function inboxMessages(locale: Locale) {
  const text = textFor(locale);
  const archived = text('Archived', '已归档');
  return {
    label: text('Inbox', '决策收件箱'),
    buttonAria: (count: number) => count > 0
      ? text(`Decision inbox (${count} open)`, `决策收件箱（${count} 项待处理）`)
      : text('Decision inbox (empty)', '决策收件箱（空）'),
    empty: text('No runs currently need your input.', '当前无待处理运行。'),
    windowNote: (window: number) => text(`Covers only the latest ${window} runs`, `只检查最近 ${window} 次运行`),
    kinds: {
      waiting_human: text('Human decision', '待人工决策'),
      ready_for_final_gate: text('Ready for sign-off', '待最终验收'),
      failed: ATTENTION[locale].failed,
      paused: ATTENTION[locale].paused,
      long_cooldown: text('Quota cooldown', '配额冷却中'),
    } satisfies Record<AttentionCategory, string>,
    targetTask: (taskId: string) => text(`Task ${taskId}`, `任务 ${taskId}`),
    targetMilestone: (milestoneId: string) => text(`Milestone ${milestoneId}`, `里程碑 ${milestoneId}`),
    targetSignOff: text('Final sign-off', '最终验收'),
    targetRun: text('Whole run', '整次运行'),
    archive: text('Archive', '归档'),
    unarchive: text('Unarchive', '取消归档'),
    archived,
    archivedToast: archived,
    unarchivedToast: text('Unarchived', '已取消归档'),
    archiveAria: (runId: string) => text(`Archive run ${runId}`, `归档运行 ${runId}`),
  };
}

function briefingMessages(locale: Locale) {
  const text = textFor(locale);
  return {
    title: text('Since you left', '离开期间'),
    markAria: text('New activity since you left', '离开期间有新动态'),
    entryLabel: text('View since you left', '查看离开期间动态'),
    loading: text('Loading activity...', '正在加载动态…'),
    loadFailed: text('Could not load updates since you left.', '无法读取离开期间动态。'),
    inFlightReview: (target: string) => text(`Independent review still running (${target})`, `独立评审仍在进行（${target}）`),
    staleWorkspace: text('The workspace changed; this decision link is stale.', '工作区已切换，原待办链接已过期。'),
    stalePolicy: text('Approval policy changed; this decision link is stale.', '审批策略已变更，原待办链接已过期。'),
    staleHandled: text('This decision was already handled; the link is stale.', '该待办已处理，原链接已过期。'),
    backToInbox: text('Back to Inbox', '回到收件箱'),
    noCursor: text(
      'No time away is recorded yet. Switch away from or close Studio and come back, and this lists what happened meanwhile.',
      '暂无离开记录。切走或关闭 Studio 后再次返回，将在此汇总期间动态。',
    ),
    empty: text('No new events since then.', '此后无新事件。'),
    since: (when: string) => text(`Since ${when}`, `自 ${when} 起`),
    runSince: (when: string) => text(`This run was read up to ${when}; only later events are listed`, `本次运行已读至 ${when}，仅显示此后的事件`),
    markAll: text('Mark all as read', '全部标为已读'),
    markRun: text('Mark as read', '标为已读'),
    openBuild: text('Open in Build', '在施工中打开'),
    openSignOff: text('Open in Sign-Off', '在验收中打开'),
    eventCount: (count: number) => text(`${count} ${count === 1 ? 'event' : 'events'}`, `${count} 个事件`),
    range: (first: string, last: string) => text(`${first} to ${last}`, `从 ${first} 到 ${last}`),
    humanInterventions: (count: number) => text(`Human interventions ${count}`, `人工介入 ${count} 次`),
    counts: {
      run_completed: text('Run completed', '运行完成'),
      run_failed: ATTENTION[locale].failed,
      run_paused: text('Run paused', '运行暂停'),
      run_resumed: text('Run resumed', '运行恢复'),
      milestones_passed: text('Milestones passed', '里程碑通过'),
      milestones_rejected: text('Milestones rejected', '里程碑退回'),
      tasks_passed: text('Tasks passed', '任务通过'),
      tasks_failed: text('Tasks failed', '任务失败'),
      tasks_escalated: text('Tasks escalated', '任务升级'),
      gate_passed: text('Gate receipts passed', '门禁回执通过'),
      gate_failed: text('Gate receipts failed', '门禁回执失败'),
      decisions_resolved: text('Human decisions resolved', '人工决策已处理'),
      diagnoses: text('Failure diagnoses', '失败诊断'),
      failure_actions: text('Retries you started after a failure', '手动失败重试'),
      failure_actions_auto: text('Retries the engine applied under the project setting', '自动失败重试'),
      diagnosis_activity: text('Other diagnosis records', '其他诊断记录'),
      plan_lint_warnings: text('Plan check warnings', '计划体检警告'),
      other: text('Other events', '其他事件'),
    },
    notableTitle: text('Notable events', '重点事件'),
    notableNone: text('No notable events', '暂无重点事件'),
    notableMore: (shown: number, total: number) =>
      text(`Showing ${shown} of ${total} notable events`, `显示 ${shown} 条，共 ${total} 条重点事件`),
    exitCode: (code: number) => text(`Exit code ${code}`, `退出码 ${code}`),
    /** A gate command that could not start: its reason replaces the exit code. */
    couldNotRun: (reason: string) => text(`Could not run: ${reason}`, `无法运行：${reason}`),
    waitingTitle: text('Waiting now', '当前等待事项'),
  };
}

function projectDefaultsMessages(locale: Locale) {
  const text = textFor(locale);
  const launch = locale === 'en' ? GUIDED_M3_EN.launch : GUIDED_M3_ZH.launch;
  return {
    title: text('Project defaults', '项目默认配置'),
    scope: launch.projectDefault,
    description: text(
      'Changes here write to .baton/baton.toml for future runs in this repository.',
      '以下修改将写入当前仓库的 .baton/baton.toml，作为后续运行的默认配置。',
    ),
    budget: launch.confirmBudget,
    rolesTitle: text('Role defaults', '角色默认配置'),
    provider: text('Provider', '服务商'),
    channel: text('Channel', '渠道'),
    model: text('Model', '模型'),
    effort: text('Effort', '思考强度'),
    customModelOption: text('Custom model...', '自定义模型…'),
    customModelInput: text('Custom model ID', '自定义模型名'),
    effortDefault: text('Model default', '模型默认'),
    rolesNote: text(
      'Each role uses these models by default. A model the planner names for a task comes first; Eco and Max quality may switch a single task to a cheaper or stronger model; with only one tool available, effort follows the budget profile.',
      '各角色默认按此配置运行。若任务有单独指定或受预算档位影响，会自动按需调整模型与思考强度。',
    ),
    policyHelp: text('Which checkpoints pause a run until you approve.', '配置运行中需暂停等待人工批准的关卡。'),
    customModelTag: text('Custom', '自定义'),
    save: text('Save role', '保存角色配置'),
    saving: text('Saving...', '保存中…'),
    loadFailed: text('Could not load project defaults.', '无法加载项目默认配置。'),
    worktreePresets: {
      title: text('Task worktree presets', '任务工作树预置'),
      note: text(
        'Writes [worktree] in .baton/baton.toml so every task worktree reuses shared dependencies and receives test configs.',
        '配置任务工作树自动共享的依赖目录与复制的测试文件（写入 [worktree]）。',
      ),
      sharedDirsLabel: text('Shared dependency directories', '共享依赖目录'),
      sharedDirsHelp: text(
        'One relative path per line (e.g. .venv, web/node_modules). Linked into each task worktree without copying.',
        '每行填一个相对路径（如 .venv、web/node_modules），以目录联接挂载进工作树，不重复拷贝。',
      ),
      copyFilesLabel: text('Copied test configuration files', '复制测试配置文件'),
      copyFilesHelp: text(
        'One relative path per line (e.g. .env.test). Unmodified copies stay hidden from git diffs and task commits.',
        '每行填一个相对路径（如 .env.test），未改动时不会污染 git 状态或被提交进分支。',
      ),
      copyFilesSecurityNote: text(
        'Task models can read files copied into the worktree. Only include local test configs here, never production secrets.',
        '任务模型可读取所列文件，切勿放入生产密钥。',
      ),
      candidatesLabel: text('Detected in workspace:', '工作区自动探测到：'),
      applyRecommended: text('Apply recommended presets', '应用推荐预置'),
      applySuccess: text('Recommended worktree presets saved.', '已保存推荐的工作树预置。'),
      editableVenvWarning: (dirs: string) => text(
        `Editable install detected in ${dirs} pointing to the main workspace; VibeBaton puts each task worktree src/ and root first on PYTHONPATH so gates import worktree code.`,
        `${dirs} 包含指向主仓库的可编辑安装。系统已优先加载工作树路径，确保门禁测试的是工作树代码。`,
      ),
      missingPathsWarning: (paths: string) => text(`Not found in workspace: ${paths}`, `当前工作区未找到以下配置路径：${paths}`),
      legacyFallbackNote: text(
        'Using default web/node_modules sharing until [worktree] is saved explicitly.',
        '尚未自定义 [worktree] 配置，当前默认共享 web/node_modules。',
      ),
      save: text('Save worktree presets', '保存工作树预置'),
      saving: text('Saving...', '保存中…'),
      saved: text('Worktree presets saved.', '工作树预置已保存。'),
      loadFailed: text('Could not load worktree presets.', '无法加载工作树预置配置。'),
    },
  };
}

const NODE_STATES_ZH: typeof NODE_STATES_EN = {
  active: '● 运行中',
  retrying: '↻ 重试中',
  escalated: '▲ 已升级',
  passed: '✓ 通过',
  failed: '✕ 失败',
};

const TUTORIAL_CHAPTERS_ZH: typeof TUTORIAL_CHAPTERS_EN = [
  {
    title: '1. 一分钟看懂 VibeBaton（大模型接力工厂）',
    summary: '把开发拆成流水线接力赛：规划、编码、测试、评审各司其职，只在关键节点花高阶模型额度。',
    points: [
      'L0（用户 + 架构模型）：在「蓝图」对齐需求与验收命令，在「验收」审阅战报并决定是否合并到主分支。',
      'L1（规划师 & 里程碑评审）：把需求拆成带依赖关系的里程碑和任务，并在每个里程碑合并前把关整体验收。',
      'L2（核心执行与逐项评审）：负责核心任务、接管 L3 阻塞升级的任务，并逐项审查常规任务代码。',
      'L3（OpenCode Go 并发工人）：在独立 Git Worktree 沙盒目录里高并发开发常规模块，改错不会污染主工作区。',
      '机械门禁：先运行本地测试与静态检查拦截低级错误，通过后再交由 L2 评审，兼顾成本与质量。',
    ],
  },
  {
    title: '2. 在工作台跑第一个真实任务',
    summary: '真实开发在工作台完成，分为蓝图、施工、验收三步。点击顶栏「返回工作台」即可开始。',
    points: [
      '蓝图：选择项目目录并连接编程工具，与架构模型对齐需求（也可直接粘贴已有 RFC），确认阵容与预算后点击「确认蓝图并开始施工」。',
      '施工：任务地图随进度实时更新，点击任意节点可查看执行详情；需要人工决策时将发送提醒。',
      '验收：审阅战报与文件变更，选择「批准并合并」或「要求修改」；合并后在主分支产生新提交前支持一键回滚。',
    ],
  },
  {
    title: '3. 新手常见问题排查（FAQ）',
    summary: '刚上手时最常见的几个问题。',
    points: [
      '问：实验室画布与真实运行有什么关系？答：实验室仅用于模拟推演，不会实际执行；真实运行的任务地图位于工作台「施工」页。如需沿用实验室阵容，可点击顶部横幅的「使用该阵容创建蓝图」。',
      '问：如何降低成本？答：在蓝图页启动栏点击「修改项目默认配置」，将预算档位设为「节省」；也可先在实验室使用「极简入门双层流」或「OpenCode Go 批量工厂」推演。',
      '问：半夜触发 429 限流或模型卡死怎么办？答：系统只把限流服务商送入冷却池，其他工具照常工作；同一任务多次不过会自动阶梯升档到更强模型。',
      '问：AI 是否会破坏 main 主分支？答：不会。所有改动均在隔离工作树与 dev 分支内进行，受文件路径白名单物理约束，最终须经人工（L0）确认方可合并到主干。',
    ],
  },
];

const LEGEND_TIERS_ZH: typeof LEGEND_TIERS_EN = [
  { key: 'L0', name: 'L0 · 头脑风暴与验收', desc: '在开工前对齐规格需求，并在最终合并前由你验收把关。' },
  { key: 'L1', name: 'L1 · 规划与里程碑评审', desc: '将主规格拆解为无环任务图，并在里程碑合并前把关质量。' },
  { key: 'L2', name: 'L2 · 核心攻坚与逐项评审', desc: '负责核心架构编写、熔断升级接管以及常规任务的逐项评审。' },
  { key: 'L3', name: 'L3 · 并发批量执行', desc: '通过 OpenCode Go 高并发完成大量常规模块与单元测试开发。' },
  { key: 'GATE', name: '机械测试门禁', desc: '先运行本地单测与静态检查拦截低级缺陷，节省上层评审额度。' },
  { key: 'MERGE', name: '里程碑分支合并', desc: '自动校验文件改动白名单并执行工作树压缩合并。' },
];

const LEGEND_EDGES_ZH: typeof LEGEND_EDGES_EN = [
  { tone: 'normal', name: '正常推进 / 校验通过', desc: '正常推进交接边（标有「通过」或「批准」；进行中为蓝色脉冲，已走过为中性实线）。' },
  { tone: 'retry', name: '本地自愈 / 退回修改', desc: '门禁失败或评审驳回时的退回路径。重试上限优先取连线的「最大循环」，未设置时取节点配置。' },
  { tone: 'escalate', name: '熔断升级专家接管', desc: '升级交接路径（标有「升级」），在低成本节点连续阻塞时自动转交专家级模型。' },
];

const SHORTCUTS_ZH: typeof SHORTCUTS_EN = [
  { keys: 'Space', desc: '播放或暂停当前工作流动画回放' },
  { keys: '← / →', desc: '单步后退或前进一帧轨迹事件' },
  { keys: 'Delete / Backspace', desc: '删除当前选中的节点或连线' },
  { keys: 'Ctrl / ⌘ + K', desc: '打开命令面板，搜索页面和操作（全站）' },
  { keys: 'Alt + T', desc: '开关术语透镜（全站）' },
];

const GUIDED_STEPS_ZH: typeof GUIDED_STEPS_EN = [
  { title: '蓝图', hint: '描述目标需求，与架构模型敲定实施方案。' },
  { title: '施工', hint: '实时追踪各模型规划、编码、测试与评审进度。' },
  { title: '验收', hint: '审查产出与验证证据，决定是否合并到主分支。' },
];

function messages(locale: Locale) {
  const text = textFor(locale);
  return {
    unattended: unattendedMessages(locale),
    launch: {
      reviewSeparation: {
        title: text('Review separation', '评审职责分离'),
        relaxed: text('Relaxed', '宽松'),
        default: text('Default', '默认'),
        strict: text('Strict', '严格'),
        relaxedHint: text('Writers may review their own changes.', '允许编写模型评审自己的改动。'),
        defaultHint: text('Use a different milestone reviewer from the last integrated writer.', '里程碑评审模型须与最后写入并合并代码的模型不同。'),
        strictHint: text('Exclude all writers from task and milestone reviews within their scope.', '任务和里程碑评审均排除相应范围内所有写过代码的模型。'),
        inactive: text('Too few eligible models to enforce separation.', '可用模型不足，暂不执行分离策略。'),
        upgrade: text('We recommend default separation for this existing project.', '建议为这个旧项目启用默认分离策略。'),
        useDefault: text('Use default', '启用默认策略'),
        dismiss: text('Do not remind me again', '不再提醒'),
        converge: text('Apply suggested reviewers', '一键调整评审阵容'),
        unresolved: text('Some conflicts still need a reviewer.', '部分冲突仍需手动选择评审模型。'),
        saving: text('Saving review policy...', '正在保存评审策略…'),
        saveFailed: text('Could not save the review policy.', '评审策略保存失败。'),
      },
    },
    nodeModel: {
      reviewSeparation: {
        title: text('Review conflicts', '评审冲突'),
        self_review: text('The writer cannot review its own changes.', '编写模型不能评审自己的改动。'),
        cross_node: text('The reviewer also wrote code in an upstream node.', '评审模型参与了上游节点的代码编写。'),
        unsatisfiable: text('No eligible reviewer is available.', '没有符合要求的评审模型。'),
        alternatives: text('Suggested reviewers', '建议的评审模型'),
        previewFailed: text('Could not check review conflicts.', '无法检查评审冲突。'),
      },
    },
    signoff: {
      reviewSeparation: {
        waived: {
          title: text('One-time review separation waiver', '单次评审分离豁免'),
          detail: text('A person allowed the same model to perform a separate review for this round.', '本轮经人工授权，允许同一模型另行执行评审。'),
        },
      },
    },
    approvalPolicy: approvalPolicyMessages(locale),
    settings: locale === 'en' ? SETTINGS_EN : SETTINGS_ZH,
    palette: locale === 'en' ? PALETTE_EN : PALETTE_ZH,
    modelPicker: {
      placeholder: text('Choose a model', '选择模型'),
      search: text('Search models', '搜索模型'),
      auto: text('Auto', '自动选择'),
      custom: (model: string) => text(`Use custom model: ${model}`, `使用自定义模型：${model}`),
      empty: text('No matching models', '没有匹配的模型'),
      cooldown: text('Cooling down', '冷却中'),
      metered_locked: text('Metered billing locked', '已锁定按量计费'),
      not_ready: text('Readiness unknown', '就绪状态未知'),
    },
    landing: {
      unavailable: text('This place cannot be opened right now: {reason}. Staying at {parent}.', '无法打开目标位置：{reason}，已停留在{parent}'),
      pendingSelection: text('Handle the pending decision first; the selected task will show afterwards', '请先处理待决事项，处理后会显示所选任务'),
      needs_local: text('Needs a local Studio connection', '需要连接本机 Studio'),
      not_in_lab: text('Unavailable in Workflow Lab', '工作流实验室内不可用'),
      stage_mismatch: text('Run stage has changed', '运行阶段已变化'),
      no_decision: text('No decision is waiting', '当前没有待处理的决策'),
      section_missing: text('Section is unavailable', '找不到对应的区块'),
      item_missing: text('Item could not be found', '找不到指定的条目'),
      timeout: text('Loading timed out', '加载超时'),
      invalid_params: text('Invalid parameters', '参数无效'),
      only_latest_failure: text('Only the latest failure is available', '仅可查看最近一次失败'),
    } satisfies { unavailable: string; pendingSelection: string } & Record<ReasonCode, string>,
    docTitle: text('VibeBaton - Multi-Agent Workflow Canvas', 'VibeBaton — 多智能体工作流画布'),
    header: {
      localConnected: text('Local mode', '本地模式'),
      standaloneDemo: text('Standalone demo', '独立演示模式'),
      languageAria: text('Interface language', '界面语言'),
      guideButton: text('Guide', '教程'),
      switchToLight: text('Switch to light theme', '切换到浅色模式'),
      switchToDark: text('Switch to dark theme', '切换到深色模式'),
      soundButtonAria: text('Liquid sound effects settings', '液体切换音效设置'),
      soundTitle: text('Interface sounds', '界面音效'),
      soundToggleLabel: text('Sound effects', '开启音效'),
      soundVolumeLabel: text('Volume', '音量'),
      soundPreview: text('Preview', '试听'),
      soundOn: text('On', '已开启'),
      soundOff: text('Off', '默认关闭'),
      modeReplay: text('Replay', '案例回放'),
      /** Navigation between the workbench and the offline workflow lab. */
      lab: text('Workflow Lab', '工作流实验室'),
      backToWorkbench: text('Back to workbench', '返回工作台'),
      projectDefaults: text('Project defaults', '项目默认配置'),
      more: text('More', '更多'),
    },
    tabs: {
      ariaLabel: text('Workspace views', '工作区视图'),
      canvas: text('Canvas', '画布'),
      sidebar: text('Sidebar', '侧边栏'),
      inspector: text('Inspector', '属性检查'),
    },
    splitPane: {
      sidebarHandleLabel: text('Resize sidebar', '调整侧边栏宽度'),
      inspectorHandleLabel: text('Resize inspector', '调整属性检查面板宽度'),
      resizeHint: text('Double-click to reset the pane width.', '双击恢复面板默认宽度。'),
    },
    sidebar: {
      presetsTitle: text('Presets', '预置工作流'),
      nodePaletteTitle: text('Node palette', '节点面板'),
      importExportTitle: text('Import / export', '导入与导出'),
      importButton: text('Import .baton.json', '导入 .baton.json'),
      exportButton: text('Export JSON', '导出 JSON'),
      shareButton: text('Share link', '分享链接'),
      validationTitle: text('Validation', '图校验'),
      notValidated: text('Not validated', '未校验'),
      valid: text('Valid', '校验通过'),
      validWithWarnings: (count: number) =>
        locale === 'en' ? `Valid - ${count} warnings` : `通过 · ${count} 条警告`,
      invalidWithErrors: (count: number) =>
        locale === 'en' ? `Invalid - ${count} errors` : `无效 · ${count} 条错误`,
      presetCounts: (nodes: number, edges: number) =>
        locale === 'en' ? `${nodes} nodes - ${edges} edges` : `${nodes} 节点 · ${edges} 连线`,
      difficulty: {
        beginner: text('Beginner', '入门'),
        intermediate: text('Intermediate', '进阶'),
        pro: text('Pro', '专业'),
        expert: text('Expert', '专家'),
        live: text('Live', '实时'),
      } as Record<string, string>,
      roleMustBeString: (index: number) =>
        locale === 'en' ? `nodes[${index}].role must be a string` : `第 ${index} 个节点的角色字段必须为字符串`,
      liveRunTitle: text('Live run workflow', '实时运行工作流'),
      liveRunHint: text('Click to view real milestones & tasks on canvas', '点击查看真实里程碑与任务 DAG'),
      liveRunTasks: (passed: number, total: number) =>
        locale === 'en' ? `${passed}/${total} tasks` : `${passed}/${total} 个任务`,
      liveRunActiveBadge: text('Live sync', '实时同步'),
    },
    transfer: {
      sectionTitle: text('Save, import & share', '工作流配方与案例分享'),
      sectionSubtitle: text('A recipe (.baton.json) is the workflow itself, saved as a file or link. A run case (.baton-case.json) is a recorded run you can import and replay on the canvas.', '配方（.baton.json）用于保存或分享工作流结构，案例（.baton-case.json）用于导出并在画布回放运行记录。'),
      recipeBadge: text('Recipe', '配方'),
      caseBadge: text('Run case', '运行案例'),
      importCard: {
        title: text('Import recipe or case', '导入配方或案例'),
        desc: text('Load a file or paste JSON or a recipe link.', '选择文件、粘贴 JSON 或配方链接。'),
      },
      exportRecipeCard: {
        title: text('Export recipe', '导出配方'),
        desc: text('Save or share the current workflow.', '保存或分享当前工作流。'),
      },
      exportCaseCard: {
        title: text('Export run case', '导出运行案例'),
        desc: text('Create a replay case with sensitive details removed.', '生成已脱敏的运行回放。'),
      },
      importModal: {
        title: text('Import recipe or case', '导入配方或案例'),
        dropHint: text('Drop a .baton.json or .baton-case.json file here, or choose a file.', '将 .baton.json 或 .baton-case.json 文件拖到此处，或点击选择文件。'),
        pasteLabel: text('Paste JSON or a recipe link', '粘贴 JSON 或配方链接'),
        detectRecipe: text('Recipe detected', '已识别配方'),
        detectCase: text('Run case detected', '已识别运行案例'),
        invalid: text('Enter a valid recipe, case, or recipe link.', '请输入有效的配方、案例或配方链接。'),
        nodes: text('Nodes', '节点'),
        edges: text('Edges', '连线'),
        duration: text('Duration', '耗时'),
        tasks: text('Tasks', '任务'),
        validationOk: text('Validation passed', '校验通过'),
        validationFail: text('Validation failed', '校验失败'),
        redactionClean: text('Redaction verified', '脱敏检查通过'),
        redactionWarn: text('Review redaction', '请检查脱敏结果'),
        applyRecipe: text('Apply recipe to canvas', '将配方应用到画布'),
        loadCase: text('Load & replay case', '加载并回放案例'),
        overwriteWarning: text('Continuing will replace the current canvas.', '继续操作将替换当前画布。'),
        errors: {
          sizeLimit: text('Transfer payload exceeds the 4 MB size limit.', '导入内容超过 4 MB 大小上限。'),
          notTransfer: text('Enter a recipe, replay case, or recipe share link.', '请输入配方、回放案例或配方分享链接。'),
          caseSchema: text('Case bundle must have schema_version baton-case/v1.', '案例文件的 schema_version 必须为 baton-case/v1。'),
          caseFields: text('Case bundle requires case_id, title, summary, and created_at strings.', '案例文件缺少 case_id、title、summary 或 created_at 文本字段。'),
          caseTutorialFlag: text('isOfficialTutorial must be a boolean.', 'isOfficialTutorial 必须为布尔值。'),
          caseMeta: text('Case meta requires run metrics, models, stages, and billing.', '案例 meta 缺少运行指标、模型、阶段或计费信息。'),
          caseRedaction: text('Case redaction_report requires all redaction counts and a clean flag.', '案例 redaction_report 缺少各项脱敏计数或 clean 标记。'),
          caseTraceEmpty: text('Case trace must contain at least one event.', '案例轨迹至少需包含一个事件。'),
          caseTraceEvent: text('Each trace event requires a numeric seq and timestamp, a kind, and replay fields.', '每个轨迹事件都需要数值型 seq 和 timestamp、kind 以及回放字段。'),
          unreachableNode: (id: string) =>
            locale === 'en' ? `Unreachable node '${id}'` : `节点“${id}”无法从任何入口到达`,
          // English mirrors the validator's own wording, so English output is unchanged.
          graph: {
            notObject: (path: string) =>
              locale === 'en' ? `${path} must be a JSON object` : `${path} 必须是 JSON 对象`,
            missingField: (path: string, name: string) =>
              locale === 'en' ? `${path} is missing required field '${name}'` : `${path} 缺少必填字段“${name}”`,
            wrongType: (path: string, name: string, type: string) =>
              locale === 'en' ? `${path}.${name} must have type ${type}` : `${path}.${name} 的类型必须是 ${type}`,
            unknownNodeType: (type: string, path: string) =>
              locale === 'en' ? `Unknown node type '${type}' at ${path}.type` : `${path}.type 的节点类型“${type}”无法识别`,
            badPosition: (path: string) =>
              locale === 'en' ? `${path}.position must have finite numeric x and y` : `${path}.position 的 x 和 y 必须是有限的数字`,
            handlesNotStrings: (path: string) =>
              locale === 'en' ? `${path} handles must be strings` : `${path} 的端口名必须是字符串`,
            maxLoopsNotInteger: (path: string) =>
              locale === 'en' ? `${path}.max_loops must be an integer` : `${path}.max_loops 必须是整数`,
            noNodes: text('Workflow graph must contain at least one node', '工作流至少需包含一个节点'),
            duplicateNode: (id: string) =>
              locale === 'en' ? `Duplicate node id '${id}'` : `节点 ID“${id}”重复`,
            duplicateEdge: (id: string) =>
              locale === 'en' ? `Duplicate edge id '${id}'` : `连线 ID“${id}”重复`,
            danglingSource: (edge: string, node: string) =>
              locale === 'en' ? `Edge '${edge}' has dangling source '${node}'` : `连线“${edge}”的起点“${node}”不存在`,
            danglingTarget: (edge: string, node: string) =>
              locale === 'en' ? `Edge '${edge}' has dangling target '${node}'` : `连线“${edge}”的终点“${node}”不存在`,
            noEntry: text('Workflow graph has no entry nodes', '工作流没有入口节点'),
            unboundedCycle: (path: string) =>
              locale === 'en' ? `Unbounded cycle without max_loops >= 1: ${path}` : `循环未设置有效的 max_loops（须 ≥ 1）：${path}`,
          },
        },
      },
      exportRecipeModal: {
        title: text('Export recipe', '导出配方'),
        assurance: text('Contains the workflow structure and every node setting as shown on the canvas, including models and gate commands. No run records or project files. Check the JSON preview before sharing.', '包含流程结构与画布节点配置（含模型与门禁命令），不含运行记录与项目文件。分享前建议在 JSON 预览中核对。'),
        download: text('Download .baton.json', '下载 .baton.json'),
        copyJson: text('Copy JSON', '复制 JSON'),
        copyLink: text('Copy recipe link', '复制配方链接'),
        copied: text('Copied to clipboard', '已复制到剪贴板'),
        previewToggle: text('JSON preview', '预览 JSON'),
        counts: (nodes: number, edges: number) =>
          locale === 'en' ? `${nodes} ${nodes === 1 ? 'node' : 'nodes'} - ${edges} ${edges === 1 ? 'edge' : 'edges'}` : `${nodes} 个节点 · ${edges} 条连线`,
        manualCopyHint: text('Copy the selected text below.', '请手动复制下方内容。'),
      },
      exportCaseModal: {
        title: text('Export run case', '导出运行案例'),
        titleLabel: text('Case title', '案例标题'),
        includeReviews: text('Include sanitized review summaries', '包含已脱敏的评审摘要'),
        anonymize: text('Anonymize run ID', '匿名化运行 ID'),
        checklistTitle: text('Redaction checklist', '脱敏检查清单'),
        secrets: text('Secrets redacted', '已遮蔽密钥'),
        paths: text('Paths anonymized', '已匿名化路径'),
        emails: text('Emails redacted', '已遮蔽邮箱地址'),
        ips: text('Private IP addresses redacted', '已遮蔽内网 IP 地址'),
        diffs: text('Raw diffs removed', '已移除原始代码差异'),
        stacks: text('Stack traces removed', '已移除堆栈追踪'),
        verifiedClean: text('Redaction verified', '脱敏检查通过'),
        notClean: text('Review redaction before sharing', '分享前请检查脱敏结果'),
        download: text('Download .baton-case.json', '下载 .baton-case.json'),
        copyJson: text('Copy case JSON', '复制案例 JSON'),
        copied: text('Copied', '已复制'),
        defaultTitle: text('Run replay', '运行回放'),
        previewReplay: text('Preview in replay player', '在播放器中预览'),
        loading: text('Preparing run case...', '正在生成运行案例…'),
        error: text('Could not prepare the run case.', '生成运行案例失败。'),
      },
      playback: {
        startPrefix: text('Start: ', '开始回放：'),
        switcherLabel: text('Choose a replay case', '选择回放案例'),
        importAnother: text('Import another case', '导入其他案例'),
        summaryPill: (elapsed: string, passed: number, total: number, { separator = text(' | ', ' · '), clean = true } = {}) =>
          locale === 'en' ? [elapsed, `${passed}/${total} tasks`, clean ? 'sanitized replay' : 'review redaction'].join(separator) : [elapsed, `${passed}/${total} 项任务`, clean ? '脱敏回放' : '请检查脱敏结果'].join(separator),
      },
    },
    nodeTypes: {
      planner_node: text('Planner', '规划'),
      router_node: text('Router', '路由'),
      worker_node: text('Worker', '执行'),
      gate_node: text('Gate', '门禁'),
      reviewer_node: text('Reviewer', '评审'),
      merge_node: text('Merge', '合并'),
      human_gate_node: text('Human gate', '人工验收'),
    } satisfies Record<NodeType, string>,
    nodeStates: locale === 'en' ? NODE_STATES_EN : NODE_STATES_ZH,
    nodeCard: {
      parallelWorkersTitle: text('Parallel workers', '并发执行数'),
      microReview: text('Micro review', '逐项评审'),
      /** Marks a node whose models were chosen by hand for this run. */
      manual: text('Custom model', '自选模型'),
    },
    canvas: {
      controls: text('Map controls', '画布控制'),
      zoomIn: text('Zoom in', '放大'),
      zoomOut: text('Zoom out', '缩小'),
      fitView: text('Fit the whole map', '适应画面'),
      interactive: text('Lock or unlock editing', '锁定或解锁编辑'),
      minimap: text('Minimap', '小地图'),
      nodeHelp: text('Press Enter to show its details.', '按回车查看详情。'),
    },
    liveClock: {
      live: text('LIVE', '实时计时'),
      liveBadgeLabel: text('Live timer running', '计时进行中'),
    },
    attention: ATTENTION[locale],
    playback: {
      scenarioAria: text('Scenario', '仿真场景'),
      scenarios: {
        happy_path: text('Happy path', '正常流转'),
        gate_retry: text('Gate retry', '门禁重试'),
        escalate: text('Escalate', '熔断升级'),
      } satisfies Record<Scenario, string>,
      scenarioModeBadge: text('Dry-run script', '演练剧本（只读演示）'),
      scenarioDescriptions: {
        happy_path: text('Rehearses a smooth pass where coding and checks succeed on the first try (read-only preview, uses no quota).', '模拟编写与测试一次通过、直达人工验收的流程（只读演示，不消耗额度）。'),
        gate_retry: text('Rehearses a failed check on attempt 1 so you can see the automatic fix-and-retest loop.', '模拟首次测试失败后，自动打回修复并重测的闭环流程。'),
        escalate: text('Rehearses a tough review finding on attempt 1 so you can see the task handed off to a stronger model.', '模拟常规模型受阻时，自动升级交由更强模型接手的流程。'),
      } satisfies Record<Scenario, string>,
      scenarioUnsupported: {
        gate_retry: (presetName) =>
          locale === 'en' ? `"${presetName}" has no failed-check retry loop, so it follows the same path as Happy path.` : `当前「${presetName}」预设未配置测试失败重试路径，推演流程与「正常流转」相同。`,
        escalate: (presetName) =>
          locale === 'en' ? `"${presetName}" has no reviewer escalation step, so it follows the same path as Happy path.` : `当前「${presetName}」预设未配置评审升级路径，推演流程与「正常流转」相同。`,
      } satisfies Record<Exclude<Scenario, 'happy_path'>, (presetName: string) => string>,
      switchScenarioPreset: (presetName: string, scriptLabel: string) =>
        locale === 'en' ? `Switch to "${presetName}" to preview ${scriptLabel}` : `切换至「${presetName}」查看${scriptLabel}演示`,
      replayButton: text('Stage 1 real-run replay (60x)', '一期实录回放（60×）'),
      replayTitle: text('VibeBaton\'s real record of building its own Stage 1: 107 minutes replayed at 60x', 'VibeBaton 首期自举开发实录：107 分钟 60 倍速回放'),
      exitReplay: text('Exit replay', '退出回放'),
      play: text('Play', '播放'),
      pause: text('Pause', '暂停'),
      stepBack: text('Step back', '单步后退'),
      stepForward: text('Step forward', '单步前进'),
      reset: text('Reset playback', '重置回放'),
      speedAria: (speed: number) =>
        locale === 'en' ? `Playback speed ${speed}x` : `回放倍速 ${speed}x`,
      stepCount: (step: number, total: number) =>
        locale === 'en' ? `Step ${step} / ${total}` : `步骤 ${step} / ${total}`,
      ready: text('Ready', '就绪'),
      waitValidation: text('Rehearsal starts once the workflow passes validation', '工作流校验通过后才能推演'),
      traceKinds: {
        node_started: text('Node started', '节点启动'),
        node_completed: text('Node completed', '节点完成'),
        node_failed: text('Node failed', '节点失败'),
        edge_traversed: text('Edge traversed', '连线流转'),
        loop_limit_reached: text('Loop limit reached', '达到循环上限'),
        graph_completed: text('Workflow completed', '流程完成'),
        graph_halted: text('Workflow halted', '流程中止'),
      } satisfies Record<TraceKind, string>,
    },
    inspector: {
      asideAria: text('Workflow inspector', '工作流属性面板'),
      tablistAria: text('Workflow inspector views', '属性检查视图'),
      tabInspector: text('Inspector', '属性检查'),
      tabTrace: text('Rehearsal & replay trace', '推演与回放轨迹'),
      detailsId: text('ID', '编号'),
      detailsName: text('Name', '名称'),
      detailsDifficulty: text('Difficulty', '难度'),
      detailsDescription: text('Description', '说明'),
      detailsNodes: text('Nodes', '节点数'),
      detailsEdges: text('Edges', '连线数'),
      emptyHint: text('Click a node or edge on the canvas to edit its name, role, model and loop limit.', '点击画布上的节点或连线，可修改名称、角色、模型和循环次数。'),
      nodeHeadingPrefix: text('Node', '节点'),
      edgeHeadingPrefix: text('Edge', '连线'),
      fields: {
        label: text('Label', '名称'),
        role: text('Role', '角色'),
        provider: text('Provider', '服务商'),
        model: text('Model', '模型'),
        maxLoops: text('Max loops', '最大循环'),
        sourceHandle: text('Route condition (source handle)', '流转条件（源端口）'),
        sourceHandlePlaceholder: text('e.g. pass, fail, critical', '如 pass、fail、critical'),
        targetHandle: text('Target handle', '目标端口'),
        targetHandlePlaceholder: text('usually in', '通常为 in'),
      },
      saveHotReload: text('Save to baton.toml (Hot-Reload)', '保存到 baton.toml（热重载）'),
      canvasImmediateNote: text('Edits here change only this Lab recipe, not your project. To change each role\'s default model, go to Settings > Roles and lineups.', '此处修改仅影响实验室配方。如需修改项目默认模型，请前往「设置 → 角色与阵容」。'),
      demoHotSwapHintPrefix: text('Run ', '本地运行 '),
      demoHotSwapHintSuffix: text(' locally to hot-swap models', ' 即可实时热切换模型'),
      traceTitle: text('Trace', '执行轨迹'),
      traceAria: text('Simulation trace', '仿真轨迹'),
      noTrace: text('No trace yet.', '暂无轨迹数据。'),
      liveSectionAria: text('Live run', '实时运行'),
      liveTitle: text('Live run', '实时运行'),
      reconnecting: text('reconnecting...', '重连中…'),
      runSyncing: text('Loading selected run...', '正在加载选中运行…'),
      runSyncFailed: text('Selected run failed to load. Refresh or choose another run.', '选中运行加载失败，请刷新或切换其他运行。'),
      runHistoryLabel: text('Run history', '历史运行切换'),
      runHistoryOption: (id: string, status: string, passed: number, total: number, elapsed: string) =>
        locale === 'en' ? `${id} - ${status} (${passed}/${total} - ${elapsed})` : `${id} · ${status}（${passed}/${total} 任务 · ${elapsed}）`,
      stageTimingTitle: text('Stage timing', '阶段耗时明细'),
      modelRuntimeTitle: text('Model runtime', '模型运行统计'),
      billingTitle: text('Token usage & cost', 'Token 用量与费用'),
      billingTotalCost: (usd: string) =>
        locale === 'en' ? `Total cost ${usd}` : `总费用 ${usd}`,
      billingTokens: (prompt: string, completion: string, cached: string) =>
        locale === 'en' ? `Prompt ${prompt} - Completion ${completion} - Cached ${cached}` : `输入 ${prompt} · 输出 ${completion} · 缓存 ${cached}`,
      billingPerModel: (prompt: string, completion: string) =>
        locale === 'en' ? `Prompt ${prompt} - Completion ${completion}` : `输入 ${prompt} · 输出 ${completion}`,
      billingExactBadge: text('Exact billing', '精确计费'),
      /** Shown instead of an amount when no call reported a cost, in every cost display. */
      billingNotReported: text('Not reported', '未上报'),
      billingCoverage: (reported: number, total: number) =>
        locale === 'en' ? `${reported} of ${total} calls reported usage` : `${total} 次调用中 ${reported} 次上报了用量`,
      totalElapsed: (elapsed: string) =>
        locale === 'en' ? `Total: ${elapsed}` : `总耗时：${elapsed}`,
      estimatedTag: text('est.', '推算'),
      callCount: (count: number) =>
        locale === 'en' ? `${count} calls` : `${count} 次调用`,
      avgDuration: (avg: string) =>
        locale === 'en' ? `avg ${avg}` : `均耗 ${avg}`,
      taskDetailHint: text('Click any task row to inspect gates, files, and audit logs', '点击任意任务行可展开门禁、白名单与评审事件详情'),
      taskDetailTitle: text('Task audit details', '任务审计详情'),
      taskDetailModel: text('Assigned model', '分配模型'),
      taskDetailDuration: text('Duration', '耗时'),
      taskDetailCounters: (heal: number, reject: number, escalated: number) =>
        locale === 'en' ? `Fixed and retried itself ${heal} - Sent back by review ${reject} - Handed to a stronger role ${escalated}` : `自愈重试 ${heal} 次 · 评审退回 ${reject} 次 · 升级接管 ${escalated} 次`,
      taskDetailFiles: text('Files it may change', '允许改动的文件'),
      taskDetailLastError: text('Latest error', '最近一次错误'),
      taskDetailEvents: text('Events of this task', '任务事件'),
      taskDetailNoEvents: text('No events recorded for this task yet.', '当前任务暂无事件记录。'),
      startRealRun: text('Go to Guided mode to start a run', '前往引导模式开始施工'),
      battleReport: text('Battle Report', '战报'),
      pauseRun: text('Pause', '暂停'),
      resumeRun: text('Resume', '恢复'),
      decisionNote: text('Decision note (optional)', '审批备注（可选）'),
      approve: text('Approve', '批准'),
      reject: text('Reject', '驳回'),
      tasksAria: text('Run tasks', '任务列表'),
      table: {
        id: text('ID', '编号'),
        title: text('Title', '标题'),
        tier: text('Tier', '层级'),
        status: text('Status', '状态'),
        assignee: text('Assignee', '执行角色'),
      },
      noTasks: text('No tasks yet.', '暂无任务。'),
      noRuns: text('No runs yet.', '暂无运行记录。'),
      runStatuses: {
        PLANNING: text('Planning', '规划中'),
        IN_PROGRESS: text('In progress', '进行中'),
        REVIEWING: text('Reviewing', '评审中'),
        GATE_CHECKING: text('Gate checking', '门禁检查中'),
        COOLDOWN: text('Quota cooldown', '配额冷却中'),
        RUNNING: text('Running', '运行中'),
        PAUSED: text('Paused', '已暂停'),
        WAITING_HUMAN: text('Waiting for human', '等待人工审批'),
        READY_FOR_FINAL_GATE: text('Ready for final gate', '等待验收'),
        COMPLETED: text('Completed', '已完成'),
        FAILED: text('Failed', '已失败'),
        HALTED: text('Halted', '已中止'),
        SUPERSEDED: text('Superseded', '已被接替'),
        SKIPPED: text('Skipped', '已跳过'),
        IDLE: text('Idle', '空闲'),
        PASSED: text('Passed', '已通过'),
        PENDING: text('Pending', '排队中'),
        REJECTED: text('Rejected', '已驳回'),
        CANCELLED: text('Cancelled', '已取消'),
        ESCALATED: text('Escalated', '已升级'),
        UNKNOWN: text('Unknown', '未知状态'),
      } as Record<string, string>,
      eventLogTitle: text('Event log', '事件日志'),
      eventLogAria: text('Run event log', '运行事件日志'),
      mergeConflictEventKinds: {
        merge_conflict_detected: text('Merge conflict detected', '检测到合并冲突'),
        merge_conflict_resolved: text('Merge conflict resolved', '合并冲突已解决'),
        merge_conflict_failed: text('Merge conflict resolution failed', '合并冲突解决失败'),
      },
      noEvents: text('No events yet.', '暂无事件。'),
      originalNote: text('Original note', '查看原文'),
      planningStageLabel: text('01_PLAN', '01_PLAN · 规划'),
      /** Stage timing label for the 00_PANEL phase. */
      panelStageLabel: text('Specialist panel', '专家会诊'),
      /** Live-graph node labels for panel-mode runs. */
      liveGraphNodes: {
        specialist: text('Specialist', '会诊专家'),
        synthesizer: text('Synthesizer', '综合裁决'),
      },
      modalReportTitle: text('Battle Report', '战报详情'),
      reportRendered: text('Rendered', '渲染视图'),
      reportRaw: text('Raw Markdown', '原始 Markdown'),
      reportCopy: text('Copy Markdown', '复制 Markdown'),
      copiedInline: text('Copied', '已复制'),
      rfcSourceLegend: text('RFC source', 'RFC 来源'),
      rfcMarkdownOption: text('RFC markdown', 'RFC Markdown 文本'),
      rfcRepoPathOption: text('Repo path', '仓库路径'),
      rfcMarkdownAria: text('RFC markdown', 'RFC Markdown 内容'),
      rfcRepoPathAria: text('Repo path', '仓库相对路径'),
      runModeLabel: text('Mode', '运行模式'),
      runModes: {
        overnight: text('overnight', '通宵无人值守'),
        interactive: text('interactive', '交互式'),
      },
      cancel: text('Cancel', '取消'),
      startRun: text('Start run', '立即启动'),
      errors: {
        enterRelativePath: text('Enter a path relative to the repository.', '请输入相对于仓库根目录的路径。'),
      },
      modalCloseAria: text('Close dialog', '关闭弹窗'),
      panelCloseAria: text('Close panel', '关闭面板'),
    },
    toasts: {
      dismiss: text('Dismiss', '关闭提示'),
      imported: (name: string) =>
        locale === 'en' ? `Imported ${name}` : `已导入工作流：${name}`,
      loadedShared: (name: string) =>
        locale === 'en' ? `Loaded shared recipe: ${name}` : `已加载分享工作流：${name}`,
      invalidShared: (reason: string) =>
        locale === 'en' ? `Invalid shared recipe link: ${reason}` : `无效的分享链接：${reason}`,
      shareCopied: text('Shareable link copied to clipboard', '已复制分享链接到剪贴板'),
      shareUpdatedBar: text('Shareable URL updated in address bar', '已将分享链接更新至地址栏'),
      replayLoaded: text('Stage 1 Real Run (v0.2.0 - 107m @ 60x) loaded', '已加载一期真实自举回放（v0.2.0 · 107 分钟 @ 60×）'),
      unknownPreset: (id: string) =>
        locale === 'en' ? `Unknown preset '${id}'` : `未知预置工作流 '${id}'`,
      savedRole: (role: string, model: string) =>
        locale === 'en' ? `Saved ${role} -> ${model} (hot-reloaded)` : `已保存 ${role} → ${model}（热重载生效）`,
      reportCopied: text('Battle report copied to clipboard', '已复制战报 Markdown 到剪贴板'),
    },
    quickStart: {
      title: text('Quick start & tutorial', '快速开始与新手教程'),
      subtitle: text('VibeBaton has a team of models build software as a relay: settle the plan in Blueprint, let it build, then you sign off and merge. This is the Lab: everything here is a simulation and never touches your project. To do real work, use Back to workbench in the header.', '通过蓝图规划、自动施工、验收合并完成开发。实验室仅用于模拟推演（不改动项目），真实运行请点击顶栏「返回工作台」。'),
      tablistAria: text('Guide sections', '教程分页'),
      tabQuickStart: text('Quick start', '快速开始'),
      tabLegend: text('Legend & shortcuts', '图例与快捷键'),
      tabTutorial: text('Tutorial', '详细教程'),
      steps: {
        tryStarterTitle: text('Play the Starter 2-Tier Flow simulation', '播放「极简入门双层流」模拟'),
        tryStarterDesc: text('Switch the canvas to the minimal OpenCode Go two-tier workflow and play one run that goes smoothly.', '将画布切换为 OpenCode Go 极简双层工作流，播放完整接力演示。'),
        watchReplayTitle: text('Watch a real development replay (60x)', '观看一次真实开发回放（60× 快放）'),
        watchReplayDesc: text('The real record of VibeBaton building itself: 3 milestones, gate catches and one escalation.', 'VibeBaton 自举开发的真实记录：含 3 个里程碑、门禁拦截与一次升级。'),
        inspectNodeTitle: text('Inspect and edit a worker node', '查看并修改一个执行节点'),
        inspectNodeDesc: text('Select a worker node on the canvas and change its tool and model on the right. Share the edited workflow with Export recipe on the left.', '选中画布上的执行节点，在右侧面板修改其工具与模型；完成后可在左侧「导出配方」分享。'),
      },
      tutorialChapters: locale === 'en' ? TUTORIAL_CHAPTERS_EN : TUTORIAL_CHAPTERS_ZH,
      legendTiersTitle: text('Tier roles & responsibilities', '层级与职责说明'),
      legendTiers: locale === 'en' ? LEGEND_TIERS_EN : LEGEND_TIERS_ZH,
      legendEdgesTitle: text('What the edge colours mean', '连线颜色说明'),
      legendEdges: locale === 'en' ? LEGEND_EDGES_EN : LEGEND_EDGES_ZH,
      shortcutsTitle: text('Shortcuts & tips', '常用快捷键'),
      shortcuts: locale === 'en' ? SHORTCUTS_EN : SHORTCUTS_ZH,
      dontShowAgain: text("Don't open automatically when I enter the Lab", '下次进入实验室时不再自动弹出'),
      getStarted: text('Get started', '开始使用'),
    },
    tour: {
      startTourButton: text('Start tour', '开始导览'),
      startTourBanner: text('Follow the highlights for a 1-minute look around the Lab.', '跟随高亮引导，1 分钟了解实验室主要区域。'),
      stepProgress: (current: number, total: number) =>
        locale === 'en' ? `Step ${current} / ${total}` : `第 ${current} 步，共 ${total} 步`,
      next: text('Next', '下一步'),
      prev: text('Back', '上一步'),
      skip: text('Skip', '跳过'),
      finish: text('Finish', '完成'),
      clickHint: text('Click the highlight or Next to continue; try things out after the tour.', '点击高亮区域或「下一步」继续，导览结束后可自由操作。'),
      steps: {
        'live-run-card': {
          title: text('Live run workflow', '实时运行工作流'),
          description: text('Follow the selected run and its milestones on the canvas.', '在画布上跟踪选中运行的里程碑进度。'),
          hint: text('Click the live run card to open its workflow.', '点击实时运行卡片打开对应的工作流。'),
        },
        'budget-profile': {
          title: text('Budget profile', '预算档位'),
          description: text('Set cost and reasoning preferences for local runs.', '为本地运行设置成本和思考强度偏好。'),
          hint: text('Compare Eco, Balanced, and Max Quality.', '查看节省、均衡和质量优先三个档位。'),
        },
        'recipe-plaza': {
          title: text('Recipe Plaza', '工作流广场'),
          description: text('Browse workflow presets by project type or local readiness.', '按项目类型或本机就绪状态筛选工作流预设。'),
          hint: text('After the tour, click a preset to load it onto the canvas.', '导览结束后，点击任意预设即可加载至画布。'),
        },
        'canvas-workspace': {
          title: text('Canvas and playback', '画布与回放'),
          description: text('View and edit the workflow graph and play a simulation with the playback bar below.', '查看和编辑工作流图，用下方回放条播放模拟。'),
          hint: text('After the tour, select a node or try the playback bar.', '导览结束后可选中节点编辑，或使用回放条体验推演。'),
        },
        'demo-playback': {
          title: text('Real development replay', '真实开发回放'),
          description: text('Even offline, watch the real record of VibeBaton building itself.', '离线状态下也可查看 VibeBaton 自举开发的真实运行记录。'),
          hint: text('After the tour, use Replay to load the record, then step through its events.', '结束后点「回放」加载记录，再逐步查看事件。'),
        },
        'inspector-live-tab': {
          title: text('Rehearsal & replay trace', '推演与回放轨迹'),
          description: text('Lists each event in the replay; click one to jump to that step. Real runs are on the Build page of the workbench.', '按时间顺序列出回放事件，点击即可跳转至对应步骤。真实运行请在工作台「施工」页查看。'),
          hint: text('After the tour, click this tab to see the trace.', '导览结束后点击该页签即可查看轨迹。'),
        },
        'start-real-run-btn': {
          title: text('Start a run', '开始运行'),
          description: text('Runs start in Guided mode, which shows the team, flow and budget for you to confirm before anything starts.', '所有真实运行均从引导模式启动，启动前将展示阵容、流程与预算供确认。'),
          hint: text('Click the button to go to Guided mode.', '点击此按钮进入引导模式。'),
        },
        'header-controls': {
          title: text('Header', '顶栏'),
          description: text('Go back to the workbench, reopen the guide, look up the glossary, open the command palette (Ctrl+K) or toggle Term Lens. Language, theme and sound are in Settings.', '提供返回工作台、教程、术语表、命令面板（Ctrl+K）与术语透镜入口；语言、主题与音效可在「设置」中调整。'),
          hint: text('Click Guide any time to return to this guide.', '可随时点击「教程」重新打开指南。'),
        },
      } satisfies Record<TourStepId, { title: string; description: string; hint: string }>,
    },
    tutorialDiagrams: {
      relayCaption: text('The four-tier relay from planning to final approval.', '从任务规划到人工验收的四层协作流程。'),
      relayAria: text('The user sets the goal, the planner defines tasks, OpenCode Go workers implement them, and mechanical checks and code review precede final user approval.', '用户确定目标，规划师拆分任务，OpenCode Go 执行节点实现需求，机械门禁和代码评审通过后由用户验收合并。'),
      guidedFlowCaption: text('From blueprint to sign-off merge.', '从制定蓝图到验收合并。'),
      guidedFlowAria: text('Settle the plan and team in Blueprint, confirm to start building, follow progress on the task map, then read the battle report and decide whether to merge.', '在蓝图中确定方案与阵容，确认后开始施工，通过任务地图跟踪进度，最终审阅战报并决定是否合并。'),
      sandboxCaption: text('Parallel worktrees and path whitelist checks protect the main branch.', '并行工作树与路径白名单保护主分支。'),
      sandboxAria: text('Workers edit in isolated Git worktrees. The path whitelist guard reverts out-of-scope changes, and merges to the main branch require final approval.', '执行节点在隔离的 Git 工作树中修改代码，路径白名单回退越界改动，合并到主分支前须通过人工验收。'),
      l0User: text('L0 (user)', 'L0 用户'),
      l1Planner: text('L1 planner', 'L1 规划师'),
      l3Workers: text('L3 OpenCode Go workers', 'L3 OpenCode Go 批量执行'),
      mechanicalGate: text('Mechanical gate', '机械门禁'),
      l2Reviewer: text('L2 reviewer', 'L2 评审'),
      finalMerge: text('L0 final merge', 'L0 验收并合并'),
      budgetRecipe: text('Blueprint + team', '蓝图与阵容'),
      wizardGuards: text('Confirm and build', '确认并开始施工'),
      liveSync: text('Build: task map', '施工：任务地图'),
      bilingualReport: text('Report + sign-off merge', '战报与验收合并'),
      worktrees: text('Isolated Git worktrees', '隔离的 Git 工作树'),
      whitelistRevert: text('Path whitelist revert', '路径白名单回退'),
      mainBranch: text('Protected main branch', '受保护的主分支'),
    },
    recipePlaza: {
      title: text('Recipe Plaza', '工作流广场'),
      filters: {
        all: text('All', '全部'),
        ready_on_host: text('Ready on host', '本机就绪'),
        same_family: text('Single vendor', '单一厂商'),
        bulk_batch: text('Bulk batch', '批量处理'),
        small_project: text('Small project', '小型项目'),
        audit: text('Audit', '审计'),
        panel: text('Panel & execute', '会诊协作'),
      } satisfies Record<'all' | 'ready_on_host' | Exclude<PresetCategory, 'general'>, string>,
      hostReady: text('Ready on host', '本机就绪'),
      hostMissing: text('Missing on host', '本机未就绪'),
      costTiers: { low: text('Low cost', '费用低'), medium: text('Medium cost', '费用中'), high: text('High cost', '费用高') } satisfies Record<CostTier, string>,
    },
    budgetProfile: {
      label: text('Budget profile', '预算档位'),
      options: {
        eco: { label: text('Eco', '节省'), tooltip: text('Favor lower-cost models and reasoning settings.', '优先选择成本较低的模型和思考强度。') },
        balanced: { label: text('Balanced', '均衡'), tooltip: text('Balance cost and reasoning effort across tasks.', '根据任务平衡成本与思考强度。') },
        max_quality: { label: text('Max quality', '质量优先'), tooltip: text('Favor the strongest available models and highest reasoning effort.', '优先选择能力更强的可用模型和更高的思考强度。') },
      } satisfies Record<BudgetProfile, { label: string; tooltip: string }>,
    },
    pricing: {
      title: text('Model pricing', '模型单价'),
      openButton: text('Model pricing', '模型单价'),
      syncButton: text('Sync official prices', '立即同步官方价'),
      lastSynced: text('Last synced', '最近同步'),
      neverSynced: text('Never synced', '尚未同步'),
      autoSyncEvery24h: text('Auto-sync every 24 hours', '每 24 小时自动同步'),
      stale: text('Cache is stale', '缓存已过期'),
      syncing: text('Syncing prices...', '正在同步价格…'),
      syncFailed: text('Could not sync official prices', '官方价格同步失败'),
      columns: {
        model: text('Model', '模型'),
        source: text('Source', '来源'),
        input: text('Input', '输入'),
        cached: text('Cached input', '缓存输入'),
        output: text('Output', '输出'),
        actions: text('Actions', '操作'),
      } satisfies Record<'model' | 'source' | 'input' | 'cached' | 'output' | 'actions', string>,
      unit: text('USD / 1M tokens', '美元 / 百万 Token'),
      sourceCustom: text('Custom', '自定义'),
      sourceOfficialCache: text('Official cache', '官方缓存'),
      sourceBuiltin: text('Built-in', '内置官方价'),
      edit: text('Edit', '编辑'),
      save: text('Save', '保存'),
      cancel: text('Cancel', '取消'),
      resetToOfficial: text('Reset to official', '恢复官方价'),
      invalidNumber: text('Enter a finite, non-negative number.', '请输入大于或等于 0 的数字。'),
      saved: text('Prices saved', '单价已保存'),
      saveFailed: text('Could not save custom prices', '保存自定义单价失败'),
      close: text('Close', '关闭'),
      searchLabel: text('Search models', '搜索模型'),
      searchPlaceholder: text('Search model name, e.g. claude, gemini, gpt...', '输入模型关键词筛选，例如 claude、gemini、gpt...'),
      clearSearch: text('Clear', '清空'),
      searchCount: (shown: number, total: number) =>
        locale === 'en' ? (shown === total ? `${total} models` : `Showing ${shown} of ${total}`) : (shown === total ? `共 ${total} 个模型` : `匹配 ${shown} / ${total} 个`),
      noMatches: text('No models match your search.', '没有匹配该关键词的模型。'),
      previousPage: text('Previous page', '上一页'),
      nextPage: text('Next page', '下一页'),
      pricePage: (page: number, total: number) =>
        locale === 'en' ? 'Page ' + page + ' of ' + total : '第 ' + page + ' / ' + total + ' 页',
    },
    nodeReadiness: {
      statuses: { ready: text('Ready', '就绪'), cooldown: text('Cooldown', '冷却中'), missing: text('Missing', '缺失') } satisfies Record<'ready' | 'cooldown' | 'missing', string>,
      doctorButton: text('Test connection (5s)', '测试连通（5 秒）'),
      demoResultNote: text('Demo mode: simulated result', '演示模式，结果为模拟'),
      doctorTimeout: text('Probe timed out after 5 seconds.', '探测在 5 秒后超时。'),
      latency: (milliseconds: number) =>
        locale === 'en' ? `${milliseconds} ms latency` : `延迟 ${milliseconds} 毫秒`,
      installHint: text('Setup hint', '配置提示'),
      dshInstallHint: text('Install the DeepSeek Harness CLI and configure your DeepSeek Harness Gateway Key.', '请安装 DeepSeek Harness CLI 并配置 DeepSeek Harness 网关密钥。'),
      pinModelOverride: text('Pin model override', '固定模型覆盖设置'),
    },
    credentials: {
      title: text('API keys', 'API 密钥'),
      keyLabels: {
        GEMINI_API_KEY: text('Gemini API Key', 'Gemini API 密钥'),
        DEEPSEEK_API_KEY: text('DeepSeek API Key (DeepSeek Harness)', 'DeepSeek API 密钥（DeepSeek Harness）'),
        OPENAI_API_KEY: text('OpenAI API Key', 'OpenAI API 密钥'),
        OPENCODE_API_KEY: text('DeepSeek Harness Gateway Key', 'DeepSeek Harness 网关密钥'),
        ANTHROPIC_API_KEY: text('Anthropic API Key', 'Anthropic API 密钥'),
        CLAUDE_CODE_OAUTH_TOKEN: text('Claude Code token (from claude setup-token)', 'Claude Code 长期令牌（claude setup-token 生成）'),
        VIBEBATON_ASSISTANT_API_KEY: text('Assistant API Key (HTTP endpoint)', '助手 API 密钥（HTTP 端点）'),
      } satisfies Record<CredentialKey, string>,
      save: text('Save', '保存'),
      clear: text('Clear', '清除'),
      help: text('Kept on this computer only, never in a repository; after saving only a masked value is shown. Check sends one read-only request and uses no chat quota.', '仅保存在本机，不写入仓库，保存后脱敏显示。「检查」仅发起只读校验，不消耗额度。'),
      notSet: text('Not set', '未设置'),
      fromEnv: text('Set by an environment variable', '已由环境变量提供'),
      savedAs: text('Saved', '已保存'),
      set: text('Set', '设置'),
      replace: text('Replace', '更换'),
      setInAssistant: text('Set on the Assistant page', '在「助手」页填写'),
      cancel: text('Cancel', '取消'),
      clearConfirm: (name: string) => locale === 'en'
        ? `Clear ${name}? Tools and models that rely on it stop working, and Studio keeps no copy. To restore it you must paste it again.`
        : `清除「${name}」？依赖它的工具和模型会停用。Studio 不留备份，恢复时要重新粘贴。`,
      clearConfirmAction: text('Clear key', '确认清除'),
      placeholder: text('Paste the key or token', '粘贴密钥或令牌'),
      savedToast: text('Credential saved', '凭据已保存'),
      clearedToast: text('Credential cleared', '凭据已清除'),
      check: text('Check', '检查'),
      checking: text('Checking...', '正在检查…'),
      verify: {
        valid: text('Valid', '有效'),
        invalid: text('Invalid: check that the key is correct and still active', '无效：请核对密钥是否正确或已失效'),
        unknown: text('Could not confirm', '无法确认'),
        not_set: text('Not set', '未设置'),
        unsupported: text('This key cannot be checked online', '此密钥无法在线检查'),
      } satisfies Record<'valid' | 'invalid' | 'unknown' | 'not_set' | 'unsupported', string>,
      reasons: {
        network: text('Service unreachable; check your network or proxy', '无法连接服务，请检查网络或代理配置'),
        rate_limited: text('Rate limited, try again later', '请求过于频繁，稍后再试'),
        unexpected_status: text('Unexpected response', '服务返回了意外的响应'),
        workspace_required: text('The key was accepted, but calls must name a workspace. Enter the Anthropic workspace ID below, then check again', '密钥已通过认证，但调用时必须指定工作区。请在下方填写 Anthropic 工作区 ID 后再检查'),
        no_endpoint: text('No HTTP endpoint is set for the assistant', '助手未设置 HTTP 端点'),
      } satisfies Record<'network' | 'rate_limited' | 'unexpected_status' | 'workspace_required' | 'no_endpoint', string>,
      workspace: {
        label: text('Anthropic workspace ID', 'Anthropic 工作区 ID'),
        help: text('Needed only for an organization-scoped Anthropic key. Copy it from the ID column on the Workspaces page of the Claude Console. Stored on this device and sent only to api.anthropic.com.', '仅组织级 Anthropic 密钥需要，可在 Claude 控制台 Workspaces 页复制（以 wrkspc_ 开头）。仅存本机，仅用于请求 api.anthropic.com。'),
        placeholder: text('For example, wrkspc_...', '例如 wrkspc_...'),
        saved: text('Workspace ID saved', '工作区 ID 已保存'),
        cleared: text('Workspace ID cleared', '工作区 ID 已清除'),
      },
    },
    wizard: {
      fields: {
        goal: text('Goal', '目标'),
        constraints: text('Constraints', '约束'),
      },
      readinessScore: (score: number) =>
        locale === 'en' ? `Readiness Score - ${score}/100` : `就绪评分 · ${score}/100`,
      warnings: {
        title: text('Warnings', '警告'),
        missingSections: text('Missing RFC sections', '缺少的 RFC 章节'),
        missingVerificationCommand: text('Add a verification command to check the run automatically.', '添加验证命令以自动检查运行结果。'),
        unsafeForOvernight: text('Resolve the RFC readiness issues before starting an overnight run.', '请处理就绪检查发现的问题，再启动通宵运行。'),
        ambiguityMarker: (marker: string) =>
          locale === 'en' ? `Replace the ambiguous marker "${marker}" with a concrete requirement.` : `用具体要求替换含义不明确的标记「${marker}」。`,
        questionInHeading: text('Rewrite the question in the RFC heading as a clear requirement.', '请将 RFC 标题中的问题改写为明确的要求。'),
        shortGoal: text('Write a goal of at least 40 characters.', '目标描述请不少于 40 字。'),
        unnumberedAcceptance: text('Number the acceptance criteria.', '请为每条验收标准编号。'),
      },
      runModes: { overnight: text('Overnight', '通宵无人值守'), interactive: text('Interactive', '交互式') } satisfies Record<'overnight' | 'interactive', string>,
    },
    guided: {
      m3: locale === 'en' ? GUIDED_M3_EN : GUIDED_M3_ZH,
      limits: runLimitMessages(locale),
      workbench: {
        stepsAria: text('Guided steps', '引导步骤'),
        waitingForRun: text('Starting the build. The task map appears as soon as the plan is ready...', '正在开始施工，计划就绪后将显示任务地图…'),
        issueCount: text('Setup issues: {count}', '环境问题 {count} 项'),
        setupNeededTitle: text('A few things to set up before you write the blueprint', '写蓝图前，先把这些准备好'),
        teamNotAccepted: text('No team has been confirmed yet. Accept the suggested one or pick the models yourself.', '还没确认阵容。可以接受推荐阵容，也可以自己选模型。'),
        stageNotReached: text('Not reached yet', '还没到这一步'),
        stageLookBack: text('Look back at this stage', '回看这个阶段'),
        stageReturn: text('Return to this stage', '回到这个阶段'),
        /** Looking back at an earlier stage of the shown run: nothing can be changed there. */
        lookBack: {
          building: text('Read-only. The blueprint cannot be changed while the build is running.', '只读，施工中不能修改。'),
          built: text('Read-only. The build is done.', '只读，施工已经结束。'),
          backToBuild: text('Back to the build', '返回施工'),
          backToSignoff: text('Back to sign-off', '返回验收'),
          rfcLoading: text('Loading the blueprint...', '正在读取蓝图…'),
          rfcMissing: text('This run kept no blueprint text.', '这次运行没有留下蓝图原文。'),
          rfcFailed: text('Could not load the blueprint.', '没能读取蓝图。'),
          rfcTruncated: text('The blueprint is long, so only the first part is shown.', '蓝图较长，只显示前面一部分。'),
          team: text('Team', '阵容'),
          teamSoFar: text('Only roles that have worked so far are listed.', '只列出已经参与的角色。'),
          teamNone: text('No role has started yet.', '还没有角色开始工作。'),
        },
        nodeHint: text('Read-only map: click any step or line to see what happened there.', '点击任意节点或连线查看详情'),
        pausedBanner: text('The run is paused. Resume where it stopped, or stop the run and replan from the blueprint.', '运行已暂停，可随时继续或停止并重新规划。'),
        executorRecoveredBanner: text('The background executor exited unexpectedly. The run was paused with its progress kept; resume when ready.', '后台进程意外中断，已暂停并保留进度，点击「继续运行」可断点续跑。'),
        archivedNotice: text('Archived (read-only)', '已归档，当前为只读状态'),
        resumeRun: text('Resume run', '继续运行'),
        currentTeamPrefix: text('Current team:', '当前阵容：'),
      },
      steps: locale === 'en' ? GUIDED_STEPS_EN : GUIDED_STEPS_ZH,
      setup: {
        ...locale === 'en' ? WORKSPACE_EN.folder : WORKSPACE_ZH.folder,
        nextStepNote: text("Once the blueprint takes shape in the next step, a workflow and team are recommended for the project's size; you can then change any role's model below the chat, or load a saved team.", '生成蓝图后会按项目规模推荐阵容，届时可随时调整或套用已保存阵容。'),
        scanClis: text('Scan AI coding tools', '扫描 AI 编程工具'),
        aiTools: text('AI coding tools', 'AI 编程工具'),
        checkingStatus: text('Checking', '检测中'),
        rescan: text('Rescan', '重新扫描'),
        scanning: text('Scanning this computer...', '正在扫描本机……'),
        scanSummary: (ready: number, total: number) =>
          locale === 'en' ? `${ready}/${total} set up` : `已配置 ${ready}/${total}`,
        filterAll: text('All', '全部'),
        filterReady: text('Set up', '已配置'),
        filterNeedsSetup: text('Needs setup', '待配置'),
        install: text('Install', '安装'),
        installing: text('Installing...', '正在安装……'),
        installConsent: text('Allow VibeBaton to run this install command:', '允许 VibeBaton 执行以下安装命令：'),
        login: text('Sign in', '登录'),
        openingLogin: text('Opening sign-in...', '正在打开登录窗口……'),
        needsLogin: text('Sign-in needed', '需要登录'),
        ready: text('Ready', '已就绪'),
        loginUnverified: text('Login unverified', '未核实登录'),
        loginUnverifiedForTool: (tool: string) =>
          locale === 'en' ? `${tool}: Login unverified` : `${tool}：未核实登录`,
        missing: text('Not installed', '未安装'),
        keysMissing: text('Key missing', '缺少密钥'),
        keysJoiner: text('or', '或'),
        downloadPrereq: (name: string) =>
          locale === 'en' ? `Download ${name}` : `下载 ${name}`,
        installPrereq: (name: string) =>
          locale === 'en' ? `Install ${name}` : `安装 ${name}`,
        prereqInstallNote: text('Running it accepts the package license terms. The system may ask for permission', '执行后将接受软件包的许可协议，系统可能要求确认权限'),
        prereqRestartNeeded: text('Installed, restart Studio to use it', '已安装，重启 Studio 后生效'),
        tiers: { official: text('Official', '官方'), community: text('Community', '社区') },
        lineupReady: text('Your lineup is ready.', '阵容已就绪。'),
        lineupMissing: text('Install or sign in to at least one AI coding tool to build a lineup.', '请至少安装并登录一个 AI 编程工具以组建阵容。'),
        presetAllProvider: (provider: string) =>
          locale === 'en' ? `All ${provider}` : `全部使用 ${provider}`,
        customizeRoles: text('Customize roles', '自定义角色分工'),
        hideCustomizeRoles: text('Hide role editor', '收起角色分工'),
        resetLineup: text('Reset to recommended', '恢复推荐搭配'),
        customBadge: text('Customized', '已自定义'),
        useLineup: text('Continue to Blueprint', '进入下一步：共创蓝图'),
        useCustomLineup: text('Continue with this team', '使用当前搭配，进入下一步'),
        savedProfilesTitle: text('Saved lineups', '已保存的阵容'),
        saveProfilePlaceholder: text('Name this lineup (e.g. Ultra + Codex)', '给当前阵容命名（如 Ultra 主力 + Codex 攻坚）'),
        saveProfileButton: text('Save lineup', '保存阵容'),
        savingProfile: text('Saving...', '正在保存…'),
        profileSaved: (name: string) =>
          locale === 'en' ? `Saved lineup "${name}".` : `已保存阵容「${name}」。`,
        profileApplied: (name: string) =>
          locale === 'en' ? `Applied saved lineup "${name}".` : `已切换为「${name}」阵容。`,
        deleteProfileAria: (name: string) =>
          locale === 'en' ? `Delete saved lineup ${name}` : `删除已保存的阵容 ${name}`,
        lastUsedBadge: text('Last used', '上次使用'),
        lastUsedNamedBadge: (name: string) =>
          locale === 'en' ? `Last Used: ${name}` : `上次使用：${name}`,
        installedDone: text('Installed and rescanned.', '安装完成并已重新扫描。'),
        ...locale === 'en' ? WORKSPACE_EN.feedback : WORKSPACE_ZH.feedback,
        effortUnverified: text('Unverified', '未经核实'),
        effortUnverifiedTitle: text('No tool or provider data confirms these levels; they are a safe default.', '未能获取工具或服务方规格，当前档位为保守默认值。'),
        savedTeamCorrected: (changes: string) =>
          locale === 'en' ? `Some saved thinking-effort settings were not offered by their tool and were changed: ${changes}.` : `已保存阵容中存在不支持的思考强度配置，已自动调整：${changes}。`,
        apiKeysTitle: text('API keys (optional)', 'API 密钥（可选，使用 API 时在此配置）'),
        apiKeysSummary: (configured: number, total: number) =>
          locale === 'en' ? `${configured}/${total} configured` : `已配置 ${configured}/${total}`,
        apiKeysShow: text('Configure API keys', '配置 API 密钥'),
        apiKeysHide: text('Hide API keys', '收起 API 密钥'),
        apiKeysNote: text('Want to run models with an API key (Gemini, DeepSeek, OpenAI, Anthropic) instead of signing in to CLIs? Paste it here - stored locally on this computer only.', '可在此直接配置各平台 API 密钥以替代命令行登录。密钥仅存本机，不会写入仓库。'),
        apiKeyPlaceholder: text('Paste API key...', '粘贴 API 密钥……'),
        apiKeySaving: text('Saving & rescanning...', '正在保存并重新扫描……'),
        apiKeySaved: text('API key updated and team rescanned.', 'API 密钥已更新，已重新检查可用模型。'),
        apiKeyEnvSource: text('Environment', '环境变量'),
        apiKeyMissing: text('Not set', '未设置'),
        needsApiKeyForTeam: (envKey: string) =>
          locale === 'en' ? `Installed, but ${envKey} is missing: add it in Settings > AI tools and keys to use it in your team.` : `已安装，缺少 ${envKey}：在「设置 → AI 工具与密钥」配置后即可加入阵容。`,
        configureApiKeyAction: text('Set API key', '配置 API 密钥'),
        teamNeedsApiKeyNote: (names: string, keys: string) =>
          locale === 'en' ? `${names} installed, but ${keys} is missing: add it in Settings > AI tools and keys to use it in your team.` : `已安装 ${names}，缺少 ${keys}：在「设置 → AI 工具与密钥」配置后即可选用。`,
        syncModels: text('Check latest models', '检查最新模型'),
        syncingModels: text('Checking models...', '正在检查更新…'),
        modelsSyncedDone: (added: number) =>
          locale === 'en' ? (added > 0 ? `Catalog synced (${added} new models added).` : 'Model catalog is up to date.') : (added > 0 ? `已检查模型库，新增 ${added} 个模型。` : '模型库已是最新。'),
        modelsDailyHint: text('Auto-checks daily; retired models are removed automatically.', '每天自动检查一次最新模型，已下架的模型会自动移除。'),
        modelsSyncFailed: text('Could not refresh the model list right now. Showing the last saved list; it will retry every hour.', '模型列表更新失败，暂显示上次缓存版本，后续将每小时自动重试。'),
        providerColumnLabel: text('Provider', '服务商'),
        modelColumnLabel: text('Model', '模型'),
        effortColumnLabel: text('Thinking effort', '思考强度'),
        modelGroupLatest: text('Latest recommended', '最新推荐模型'),
        modelGroupLegacy: text('More models', '更多可选模型'),
        effortUnsupported: text('This tool does not let you adjust thinking effort.', '该工具不支持调整思考强度。'),
        /** Switch beside the effort for a model whose tool offers the fast tier. */
        speedFast: text('Fast', '快速'),
        speedFastHint: text('About 2x faster replies; uses more of your plan quota.', '回复约快 2 倍，消耗更多订阅额度。'),
      },
      brainstorm: {
        openTitle: text('Tell me in one sentence what you want to make', '简要描述目标需求'),
        openHint: text('No need to have it all worked out. I will ask one short question at a time.', '无需一次写全，系统将逐步提问补全细节。'),
        examplesTitle: text('Or start from an example:', '或从示例开始：'),
        moreExamples: text('More ideas', '更多灵感'),
        inputPlaceholder: text('For example: add a button that exports the order list to a spreadsheet', '例如：加一个按钮，把订单列表导出成表格'),
        inputHint: text('Enter to send, Shift+Enter for a new line', 'Enter 发送，Shift+Enter 换行'),
        send: text('Send', '发送'),
        notSure: text("I'm not sure, you decide", '暂不确定，由 AI 拟定'),
        typewriter: text('Typing effect', '打字效果'),
        restart: text('Start over', '重新开始'),
        restartConfirm: text('Clear this conversation and the blueprint draft?', '确认清空本次对话与蓝图草稿？'),
        restartConfirmBody: text('This cannot be undone. Runs already in progress are not affected.', '清空后无法恢复，进行中的运行不受影响。'),
        restartConfirmAction: text('Clear and start over', '清空并重新开始'),
        waitUnderstanding: text('Reading your idea...', '正在分析需求…'),
        waitDrafting: text('Updating the blueprint, this usually takes 10-40 seconds...', '正在整理蓝图，通常需要 10–40 秒…'),
        waitSlow: text('Taking longer than usual, still working on it...', '耗时较长，仍在整理中…'),
        blueprintTitle: text('Blueprint', '蓝图'),
        emptyCard: text('Your blueprint lights up here, item by item, as we talk.', '随着需求明确，蓝图条目将逐步生成。'),
        progress: (clear: number, total: number) =>
          locale === 'en' ? `Clear: ${clear}/${total}` : `已明确 ${clear}/${total}`,
        progressAssumed: (count: number) =>
          locale === 'en' ? `, ${count} picked by the AI for you` : `，AI 默认假设 ${count} 项`,
        items: {
          what: text('What to make', '目标功能'),
          who: text('Who it is for', '目标用户'),
          scope: text('How far this round goes', '功能范围'),
          limits: text('What must not change', '修改边界'),
          done: text('How we know it is done', '验收标准'),
        },
        statuses: { clear: text('Clear', '已明确'), assumed: text('Picked by the AI for you', 'AI 默认假设'), open: text('Not discussed yet', '待明确') },
        editItem: text('Change', '修改'),
        editPrefill: (item: string) =>
          locale === 'en' ? `About "${item}", I want to change it to: ` : `关于「${item}」，调整为：`,
        assumptionsTitle: text('The AI picked these for you. Check them before you start; to change one, click Change on that item above.', '以下为 AI 默认假设，开工前请核对，有误可点击对应项修改。'),
        notReadyMissing: (items: string) =>
          locale === 'en' ? `Still to talk about: ${items}.` : `尚有待明确项：${items}。`,
        notReadyCheck: text('One thing is missing: a way to check the work is done, such as a test command. Tell the AI how you would check it, or let it pick one.', '缺少验收方式（如测试命令），请补充或由 AI 代为拟定。'),
        notReadyLineup: text('Connect an AI tool in Workspace before starting.', '请先在「工作区」连接一个 AI 工具，再开工。'),
        offlineNotice: text('No AI tool answered, so this blueprint was put together from your own words. Connect a tool in Workspace to get follow-up questions.', '暂无可用 AI 工具，当前蓝图仅基于输入原文整理。连接工具后可继续细化。'),
        liveFailed: (reason: string) =>
          locale === 'en' ? `The AI did not answer this time, so this draft was put together from your own words. Reason: ${reason}` : `本次 AI 响应失败，以下为基于输入原文整理的草稿。原因：${reason}`,
        retry: text('Try again', '重试'),
        confirmLaunch: text('Confirm Blueprint & start building', '确认蓝图并开始施工'),
        launching: text('Starting the build...', '正在开始施工…'),
        showRfc: text('Show technical document', '查看技术文档'),
        hideRfc: text('Hide technical document', '收起技术文档'),
      },
      crossReview: {
        switchLabel: text('Cross-review', '交叉复核'),
        ineligibleReasons: {
          single_model: text('Cross-review needs at least two different models. Change the model of one specialist above.', '交叉复核需至少两种不同模型，请在上方「调整专家」中更换其中一位的模型。'),
          too_many_models: text('Cross-review supports up to three distinct models.', '交叉复核最多支持三种模型。'),
          ineligible: text('Cross-review needs a ready synthesizer and two or three different models.', '交叉复核需配置 1 个就绪的汇总模型及 2–3 种不同模型。'),
        } satisfies Record<CrossReviewIneligibleReason, string>,
        title: text('Enable cross-review', '开启交叉复核'),
        seats: text('Specialists', '参与的专家'),
        synthesizer: text('Synthesizer', '汇总模型'),
        plannedCallsChange: (before: number, after: number) =>
          locale === 'en' ? `Planned calls ${before} -> ${after}` : `计划调用 ${before} -> ${after} 次`,
        limitsInEffect: text('Run limits', '运行上限'),
        costNote: text("Each model reads the other specialists' reports once more, which uses more tokens or subscription quota.", '各模型需额外审阅一轮其他专家报告，将增加 token 或订阅额度消耗。'),
        confirmEnable: text('Confirm enable', '确认开启'),
        cancel: text('Cancel', '取消'),
        planChanged: text('The cross-review plan changed. Confirm the updated plan to continue.', '交叉复核计划已变更，请确认更新后的计划。'),
        endorse: text('Endorse', '支持'),
        challenge: text('Challenge', '质疑'),
        notReviewed: text('Not reviewed', '未复核'),
        codeContentUnverified: text('Code content unverified', '代码内容未核实'),
        synthesizerVerdict: text('Synthesizer verdict', '综合裁决'),
      },
      /** The Blueprint fast lane for people who already have their RFC written. */
      pasteRfc: {
        title: text('Already have a written plan (an RFC)? Paste it here', '已有方案（RFC）？直接粘贴导入'),
        editTitle: text('Edit the existing plan (RFC) directly', '在原方案（RFC）基础上直接修改'),
        hint: text('Paste or type the whole document, or drop a .md or .txt file onto the box. It is checked as you go; no chat needed.', '支持直接输入、粘贴，或拖入 .md / .txt 文件，实时校验无需对话。'),
        switchToPaste: text('Paste an RFC instead', '改为粘贴 RFC'),
        switchToEdit: text('Edit the RFC directly', '直接修改原 RFC'),
        switchToChat: text('Describe it in a chat instead', '改为对话描述'),
        previewTitle: text('Preview', '预览'),
        previewEmpty: text('Your document shows here as you paste or type it.', '粘贴或输入后，文档预览将在此显示。'),
        reviewDraftLaunch: text('Prepare to launch this draft', '使用当前草稿准备启动'),
        recommending: text('Working out the team for this document...', '正在根据文档推荐阵容…'),
        recommendFailed: text('Could not work out the team for this document.', '未能根据文档推荐阵容。'),
        retry: text('Try again', '重试'),
        dropTooLarge: text('This file is too large. Drop a text file under 256 KB.', '文件过大，请拖入 256 KB 以内的文本文件。'),
        dropNotText: text('Only text files (.md or .txt) can be dropped here.', '仅支持拖入文本文件（.md 或 .txt）。'),
        draftActions: {
          formatWithModel: text('Format with model', '用模型整理 RFC'),
          fillTemplate: text('Fill template', '填入模板'),
          appendMissingSections: text('Append missing sections', '补齐缺失章节'),
          viewTemplate: text('View template', '查看模板'),
          copyTemplate: text('Copy template', '复制模板'),
          copyFormattingPrompt: text('Copy formatting prompt', '复制整理提示词'),
          carryDraftIntoChat: text('Carry draft into chat', '带草稿转入对话'),
          clipboardUnavailable: text('Clipboard unavailable. Select and copy the text manually.', '剪贴板不可用，请手动选择并复制文本。'),
          templateAlreadyComplete: text('All template sections are present.', '五个模板章节均已存在。'),
        },
        format: {
          start: text('Start formatting', '开始整理'),
          elapsedSeconds: (seconds: number) =>
            locale === 'en' ? `Formatting... ${seconds}s` : `正在整理，已用 ${seconds} 秒`,
          adopt: text('Adopt', '采用'),
          downloadMd: text('Download .md', '下载 .md'),
          restoreOriginal: text('Restore original', '恢复原稿'),
          confirmRestoreTitle: text('Restore original draft?', '恢复原稿？'),
          confirmRestoreBody: text('This will replace the edits you made after adopting the preview.', '恢复原稿会覆盖采用预览后手动修改的内容。'),
          noReadyModel: text('No ready models available.', '当前无就绪模型。'),
          failed: text('Formatting failed. Try again.', '整理失败，请重试。'),
        },
      },
      nodeDetail: {
        title: text('Task details', '任务详情'),
        summary: text('What happened', '执行摘要'),
        model: text('Model', '模型'),
        elapsed: text('Time spent', '耗时'),
        cost: text('Cost', '成本'),
        tests: text('Tests', '测试'),
        changedFiles: text('Changed files', '改动的文件'),
        verdict: text('Reviewer verdict', '评审结论'),
        close: text('Close', '关闭'),
        backToOverview: text('Back to run overview', '返回运行总览'),
        loadFailed: text('Could not load the task details', '任务详情加载失败'),
        statuses: {
          PENDING: text('PENDING', '待运行'),
          RUNNING: text('RUNNING', '运行中'),
          GATE_CHECKING: text('Gate checking', '门禁检查中'),
          REVIEWING: text('REVIEWING', '评审中'),
          COOLDOWN: text('COOLDOWN', '限流冷却中'),
          WAITING_HUMAN: text('Waiting human', '待人工决策'),
          PASSED: text('PASSED', '已通过'),
          FAILED: text('FAILED', '失败'),
          SKIPPED: text('SKIPPED', '已跳过'),
        } as Record<string, string>,
        testStatuses: {
          passed: text('passed', '已通过'),
          failed: text('failed', '未通过'),
          not_run: text('not run', '尚未运行'),
          not_configured: text('not configured', '未配置测试命令'),
        } as Record<string, string>,
        verdicts: {
          PASS: text('PASS', '通过'),
          MINOR_FIX: text('Minor fix', '建议小幅修改'),
          MAJOR_REWORK: text('Major rework', '需要返工'),
          PLAN_AMENDMENT: text('Plan amendment', '需要调整计划'),
        } as Record<string, string>,
      },
      decision: decisionMessages(locale),
      /** Build: the read-only relay graph, the context drawer and the handoff card. */
      relay: {
        legendAria: text('What the lines mean', '连线的含义'),
        legendRecorded: text('Solid: an event records this handoff', '实线：已实际发生'),
        legendPlanned: text('Dashed: drawn from the plan only, no event records a handoff', '虚线：计划路径（尚未触发）'),
        drawerAria: text('Details for what you selected', '所选对象的说明'),
        locate: text('Go to the current step', '定位到当前节点'),
        nodeRole: text('step', '节点'),
        waitingForYou: text('Waiting for you', '等待你决定'),
        handoffAria: (from: string, to: string) =>
          locale === 'en' ? `Handoff from ${from} to ${to}` : `从「${from}」交接给「${to}」`,
        nodeHandoffs: text('Handoffs', '上下游交接'),
        receivedFrom: text('From', '来自'),
        passedTo: text('To', '交给'),
        details: text('Technical details', '技术细节'),
        unknown: text('Unknown', '未知'),
        notRecorded: text('Not recorded', '未记录'),
        handoffsFailed: text('Could not load the handoff records. Lines without a loaded record stay dashed.', '交接记录加载失败，暂以虚线显示计划路径。'),
        retry: text('Try again', '重试'),
        failureRecovery: failureRecoveryMessages(locale),
        /** Models chosen by hand for one task or milestone that has not run yet. */
        nodeModels: {
          taskTitle: text('Models for this task', '任务模型'),
          milestoneTitle: text('Models for this milestone', '里程碑模型'),
          taskHint: text('Changes apply when this task starts.', '修改将在任务启动时生效。'),
          milestoneHint: text('Changes apply starting with the next review or fix.', '改动从下一次评审或修复起生效。'),
          executeModel: text('Execution model', '执行模型'),
          taskReviewModel: text('Per-task review model', '逐任务评审模型'),
          taskReviewNote: text('Used only if this task has its own review.', '仅在该任务启用逐任务评审时生效。'),
          reviewModel: text('Review model', '评审模型'),
          fixModel: text('Fix model', '修复模型'),
          model: text('Model', '模型'),
          effort: text('Thinking effort', '思考强度'),
          useDefault: text('Use default', '沿用默认'),
          apply: text('Apply', '应用'),
          reset: text('Reset to defaults', '恢复默认'),
          saveFailed: text('Could not save model settings.', '未能保存模型设置。'),
          errors: {
            NODE_NOT_EDITABLE: text('This task has started or this milestone has finished, so its models can no longer be changed.', '任务已开始或里程碑已结束，无法再修改模型。'),
            RUN_STALE: text('This run has finished, so models can no longer be changed.', '本次运行已结束，无法修改模型。'),
            RUN_SUPERSEDED: text('This run was replaced by a newer one, so models can no longer be changed.', '本次运行已被新运行替代，无法修改模型。'),
            PROVIDER_NOT_READY: text('That tool is not ready. Check it in Workspace & tools, then try again.', '该工具尚未就绪，请在「工作区与工具」中检查后重试。'),
            unknown_provider: text('That tool is not set up for this project.', '当前项目未配置该工具。'),
            http_provider_cannot_edit: text('This model can only review, not execute tasks or fix. Choose another model.', '该模型仅支持评审，无法执行任务或修复，请更换其他模型。'),
            invalid_model: text('This model or thinking effort is not available. Choose one from the list.', '该模型或思考强度不可用，请从列表中重新选择。'),
            invalid_request: text('Could not apply this change. Refresh and try again.', '无法应用本次修改，请刷新后重试。'),
          } satisfies Record<NodeModelErrorCode, string>,
        },
        decisionTitle: (taskId: string) =>
          locale === 'en' ? `Task ${taskId} needs a decision from you` : `任务 ${taskId} 待人工决策`,
        replyToTask: (taskId: string) =>
          locale === 'en' ? `Reply to task ${taskId}` : `回复任务 ${taskId}`,
        /** Names the run a task decision belongs to, next to its short ID. */
        inRun: text('Run', '运行'),
        viewingRun: text('You are viewing another run', '正在查看另一次运行'),
        backToCurrent: text('Back to the current run', '回到当前运行'),
        backToBlueprint: text('Back to the blueprint', '回到蓝图'),
        loadingRun: (shortId: string) =>
          locale === 'en' ? `Loading run ${shortId}...` : `正在读取运行 ${shortId}…`,
        loadRunFailed: (shortId: string) =>
          locale === 'en' ? `Could not load run ${shortId}.` : `无法加载运行 ${shortId}。`,
        /** A decision of the whole run, for example a milestone review asking to change the plan. */
        runDecisionTitle: (shortId: string) =>
          locale === 'en' ? `Run ${shortId} needs a decision from you` : `运行 ${shortId} 待人工决策`,
        runDecisionMilestone: (milestoneId: string) =>
          locale === 'en' ? `The review of milestone ${milestoneId} asks for your call.` : `里程碑 ${milestoneId} 评审待人工裁决。`,
        runDecisionHint: text('Approve to let the run go on, or reject to pause it. A note for the team is optional.', '批准后继续运行，驳回将暂停。'),
        approveRun: text('Approve and let the run continue', '批准并继续运行'),
        rejectRun: text('Reject and pause the run', '驳回并暂停运行'),
        overview: {
          title: text('Run overview', '运行总览'),
          statuses: {
            PLANNING: text('The team is planning the work.', '正在规划工作。'),
            RUNNING: text('The team is working on the tasks.', '各模型正在完成任务。'),
            WAITING_HUMAN: text('The team is waiting for your decision.', '等待人工决策。'),
            PAUSED: text('The run is paused.', '运行已暂停。'),
            FAILED: text('The run stopped because something failed.', '运行因异常中止。'),
            READY_FOR_FINAL_GATE: text('The work is done and waits for your sign-off.', '施工已完成，等待最终验收。'),
            COMPLETED: text('The run is finished.', '运行已结束。'),
            SUPERSEDED: text('A newer run replaced this one.', '本次运行已被新运行取代。'),
          } as Record<string, string>,
          statusOther: (status: string) =>
            locale === 'en' ? `The run reports the status ${status}.` : `当前状态：${status}`,
          tasksDone: (done: number, total: number) =>
            locale === 'en' ? `${done} of ${total} tasks done` : `已完成 ${done} / ${total} 个任务`,
          holder: (names: string) =>
            locale === 'en' ? `Working now: ${names}` : `正在进行：${names}`,
          noHolder: text('No step is working right now.', '当前无进行中的环节'),
          runStatus: text('Status code', '状态代码'),
          pauseRun: text('Pause the run', '暂停运行'),
          resumeRun: text('Resume the run', '继续运行'),
          stopRun: text('Stop the run and return to the blueprint', '停止运行并回到蓝图'),
          exportCase: text('Export anonymized case', '导出脱敏案例'),
          planLint: {
            title: text('Plan check', '计划体检'),
            warnings: text('Warnings', '警告'),
            info: text('Notes', '提示'),
            undetermined: text('Undetermined', '未能判定'),
            none: text('No issues found', '未发现问题'),
            noRecord: text('This run has no plan check record', '本次运行无计划体检记录'),
            relinted: text('Rechecked after the plan changed', '计划变更后重新体检'),
            failed: text('Plan check failed', '计划体检出错'),
            expand: text('Show details', '展开'),
            collapse: text('Hide details', '收起'),
            checks: {
              verify_scope: text('Verify command outside the whitelist', '验证命令超出白名单'),
              criterion_unscheduled: text('Bound command not scheduled', '绑定命令未安排运行'),
              criterion_unbound: text('Criterion not bound', '验收条件未绑定'),
              parallel_overlap: text('Parallel task whitelists overlap', '并行任务白名单重叠'),
              empty_scope: text('Empty whitelist', '白名单为空'),
            } satisfies Record<PlanLintCheck, string>,
          },
        },
        panelTrace: {
          loading: text('Loading the consultation record...', '正在读取会诊记录…'),
          loadFailed: text('The consultation record could not be loaded.', '会诊记录读取失败。'),
          noRecord: text('No structured consultation record exists for this run.', '本次运行无结构化会诊记录。'),
          noRecordForMember: text('The consultation record has no entry for this specialist.', '会诊记录中无该专家条目。'),
          failedTitle: text('This specialist failed. Recorded error:', '该专家调用失败。记录的错误：'),
          noErrorRecorded: text('No error text was recorded.', '未记录错误信息。'),
          unstructured: text('This report did not follow the required structure, so it could not be split into proposals. Full text:', '报告格式不规范，无法拆分为提议，以下为原文：'),
          reportUnavailable: text('The report file could not be read.', '报告文件无法读取。'),
          truncated: (bytes: number) =>
            locale === 'en' ? `Showing the first 200,000 bytes of ${bytes}.` : `仅显示前 200,000 字节（共 ${bytes} 字节）。`,
          headings: {
            finding: text('Findings', '发现'),
            recommendation: text('Recommendations', '建议'),
            risk: text('Risks and open questions', '风险与未决问题'),
          } satisfies Record<'finding' | 'recommendation' | 'risk', string>,
          noneUnderHeading: text('None', '无'),
          citedPaths: text('Cited paths', '引用路径'),
          notFound: text('not found', '未找到'),
          byline: text('Synthesizer:', '综合裁决：'),
          adoptedIn: (topic: string) =>
            locale === 'en' ? `adopted in ${topic}` : `在「${topic}」中采纳`,
          turnedDownIn: (topic: string) =>
            locale === 'en' ? `turned down in ${topic}` : `在「${topic}」中未采纳`,
          conflictIn: (topic: string) =>
            locale === 'en' ? `named as both adopted and turned down in ${topic}; recorded as invalid` : `在「${topic}」中同时被列为采纳与未采纳，记为无效`,
          notReferenced: text('Not referenced by the synthesizer', '综合裁决未引用'),
          reasonLabel: text('Reason:', '理由：'),
          noReason: text('No reason given.', '未给出理由。'),
          fullReport: text('Full report', '完整报告'),
          decisionsMissing: text('The synthesizer returned no decision list. The master spec is used as written.', '综合裁决没有返回决策清单，主规格按原文使用。'),
          decisionsMalformed: text('The synthesizer returned a decision list that could not be read. The master spec is used as written.', '综合裁决返回的决策清单无法解析，主规格按原文使用。'),
          decisionsErrorLabel: text('Decision list error', '决策清单错误'),
          decisionsHaveInvalid: text('Some decisions name proposals that do not exist. Those references are marked invalid.', '部分决策引用了不存在的提议，已标为无效。'),
          noDisagreement: text('No disagreement was recorded.', '未记录任何分歧。'),
          disagreementsTitle: text('Disagreements', '分歧'),
          otherDecisionsTitle: text('Other decisions', '其他决策'),
          decisionLabel: text('Decision:', '决定：'),
          ruleLabel: text('Rule applied:', '依据规则：'),
          rules: {
            code_truth_and_security: text('Verified code truth and security', '已核实的代码事实与安全'),
            simplicity: text('Simplicity', '简单优先'),
            ux_refinement: text('UX refinement', '体验打磨'),
            project_rule: text('Project rule', '项目仲裁规则'),
            unspecified: text('Not stated', '未说明'),
          } satisfies Record<'code_truth_and_security' | 'simplicity' | 'ux_refinement' | 'project_rule' | 'unspecified', string>,
          sideAdopted: text('Adopted (as stated by the synthesizer)', '已采纳'),
          sideTurnedDown: text('Turned down (as stated by the synthesizer)', '未采纳'),
          noneAdopted: text('No proposal adopted.', '未采纳任何提议。'),
          invalidRefsTitle: text('Invalid proposal references', '无效的提议引用'),
          invalidRole: {
            adopted: text('named as adopted; no such proposal', '列为采纳，但无此提议'),
            turned_down: text('named as turned down; no such proposal', '列为未采纳，但无此提议'),
            conflict: text('named as both adopted and turned down', '同时列为采纳与未采纳'),
          } satisfies Record<'adopted' | 'turned_down' | 'conflict', string>,
          openProposal: (id: string, perspective: string) =>
            locale === 'en' ? `Open proposal ${id} from ${perspective}` : `打开 ${perspective} 的提议 ${id}`,
          masterSpecTitle: text('Master spec', '主规格'),
          masterSpecUnavailable: text('The master spec file could not be read.', '主规格文件无法读取。'),
          countsLine: (proposals: number, decisions: number, disagreements: number) =>
            locale === 'en' ? `${proposals} proposals, ${decisions} decisions, ${disagreements} disagreements` : `${proposals} 条提议，${decisions} 项决策，${disagreements} 处分歧`,
        },
        node: {
          states: {
            idle: text('Not started yet', '未开始'),
            active: text('Working now', '正在进行'),
            passed: text('Done', '已完成'),
            retrying: text('Retrying or paused', '正在重试或已暂停'),
            escalated: text('Handed up for a stronger review', '已升级至高阶评审'),
            failed: text('Failed', '失败'),
          } satisfies Record<ExecutionState, string>,
          kinds: {
            router_node: text('This step sends each task to the worker for its tier.', '按任务级别分派执行者'),
            gate_node: text('This step runs checks before work continues.', '运行自动检查，通过后继续'),
            planner_node: text('This step turns the blueprint into tasks.', '将蓝图拆解为任务图'),
            reviewer_node: text('This step reviews the finished tasks of one milestone before the work moves on.', '评审里程碑内已完成的任务'),
            human_gate_node: text('This is the last check before the result lands on your main branch.', '合并到主分支前的最终人工验收'),
            worker_node: text('This expert gives an opinion before the plan is made.', '制定计划前提供专家意见'),
            merge_node: text('This step combines the expert opinions into one input for the plan.', '汇总各位专家意见作为规划输入'),
          } as Record<string, string>,
          status: text('Status', '状态'),
          role: text('Role', '角色'),
          cost: text('Cost', '成本'),
          portsTitle: text('Connections', '连接端口'),
          ports: {
            in: text('Receives work from the previous step.', '接收上一步的工作。'), fix: text('Receives work sent back for changes.', '接收退回修改的工作。'),
            dag: text('Sends the task map.', '传出任务地图。'), critical: text('Sends a critical task.', '分派关键任务。'), routine: text('Sends a routine task.', '分派常规任务。'),
            rfc: text('Sends the written plan.', '传出书面方案。'), out: text('Sends the result to the next step.', '将结果传递至下一步。'),
            pass: text('Checks passed. Work can continue.', '检查通过，可以继续。'), approve: text('The review accepted the work.', '评审通过。'),
            fail: text('A check failed. The work needs attention.', '检查失败，需要处理。'), reject: text('The review declined the work.', '评审驳回。'),
            minor_fix: text('Sends the work back for a small change.', '退回做小幅修改。'), escalate: text('Asks for a higher-level review.', '交给更高层级评审。'),
          } as Record<string, string>,
          skippedInLean: text('Skipped in lean flow (no planner call)', '精简流程已跳过（未调用规划模型）'),
          notCalled: text('Not called', '未调用'),
          noModelCall: text('No model call', '无模型调用'),
        },
        handoff: {
          eyebrow: text('Handoff', '交接'),
          recorded: (time: string) =>
            locale === 'en' ? `Handoff recorded - ${time}` : `已记录交接 · ${time}`,
          unknownStatus: text('Unknown: no event records this handoff', '暂无交接记录'),
          recordedSummary: (from: string, to: string) =>
            locale === 'en' ? `${from} handed the work on to ${to}.` : `${from} 已移交至 ${to}。`,
          unknownSummary: text('This line follows the plan only. Each item below shows what was recorded, or says Unknown.', '此为计划路径，尚未触发实际交接。'),
          deliverables: text('Model calls', '模型调用'),
          sides: { from: text('Handing over', '交出方'), to: text('Taking over', '接手方') },
          callStatus: text('Result', '结果'),
          viewPrompt: text('View prompt', '查看提示词'),
          viewOutput: text('View output', '查看输出'),
          loading: text('Loading...', '正在读取…'),
          truncated: text('Only the first part is shown.', '仅展示前段内容。'),
          changedFiles: text('Changed files', '改动文件'),
          noChangedFiles: text('No changed files', '无改动文件'),
          gates: text('Gate checks', '门禁'),
          noReceipts: text('No gate receipts', '无门禁回执'),
          exitCode: (code: number) =>
            locale === 'en' ? `exit code ${code}` : `退出码 ${code}`,
          /** A gate command that could not start: its reason replaces the exit code. */
          couldNotRun: (reason: string) =>
            locale === 'en' ? `Could not run: ${reason}` : `无法运行：${reason}`,
          receiptPassed: text('Passed', '通过'),
          receiptFailed: text('Failed', '失败'),
          scopes: {
            task: text('Task check', '任务检查'),
            milestone: text('Milestone gate', '里程碑门禁'),
            merge: text('Merge gate', '合并门禁'),
            final: text('Final approval', '验收'),
          } satisfies Record<'task' | 'milestone' | 'merge' | 'final', string>,
          outputTail: text('End of the output', '输出末尾'),
          review: text('Review verdict', '评审结论'),
          reviewer: text('Reviewer', '评审方'),
          takeover: text('Current progress', '当前进展'),
          takeoverStatus: text('Status', '状态'),
          takeoverHolder: text('Handled by', '负责者'),
          blocked: text('Latest error', '最近一次错误'),
          noBlocked: text('No error recorded', '无错误记录'),
        },
      },
      /** Build and Sign-Off: the bottom dock with the latest event, the timeline, model calls and gate receipts. */
      evidence: {
        title: text('Acceptance criteria and their evidence', '验收条件与证据'),
        plainGuide: text('Left: each acceptance criterion in the blueprint. Right: the evidence found. Green means every linked gate passed, red means one failed; gray rows were not verified automatically and need your own check.', '对照验收条件与检查证据：绿标为门禁通过，红标为失败，灰标需人工确认。'),
        plainLabel: text('In plain words:', '通俗说明：'),
        note: text('A row is linked only when its own text names a gate command or a file word for word. Nothing is guessed.', '仅当验收条件明确提及命令或文件时才自动关联。'),
        summary: (passed: number, failed: number, total: number, environmentError?: number) =>
          locale === 'en' ? `${passed} of ${total} criteria have a gate receipt that passed`
          + (failed > 0 ? `; ${failed} have a gate receipt that failed` : '')
          + (environmentError && environmentError > 0 ? `; ${environmentError} could not run because of the environment` : '') : `共 ${total} 条验收条件：${passed} 条门禁通过`
            + (failed > 0 ? `，${failed} 条门禁失败` : '')
            + (environmentError && environmentError > 0 ? `，${environmentError} 条因环境异常未运行` : ''),
        criterion: text('Criterion', '验收条件'),
        evidenceColumn: text('Evidence', '证据'),
        states: {
          receipt_passed: text('Gate receipt: passed', '门禁回执：通过'),
          receipt_failed: text('Gate receipt: failed', '门禁回执：失败'),
          receipt_environment_error: text('Could not run', '环境无法运行'),
          files_only: text('Changed files only', '仅有改动文件'),
          not_linked: text('Not linked', '未关联'),
          bound_not_run: text('Bound, not run', '已绑定但未运行'),
        } satisfies Record<'receipt_passed' | 'receipt_failed' | 'receipt_environment_error' | 'files_only' | 'not_linked' | 'bound_not_run', string>,
        passedNote: text('Automated checks ran and passed, confirming this requirement is met.', '关联检查已全部通过。'),
        failedNote: text('Automated checks failed, so this requirement is not met yet. Open the details below or select this row to request changes.', '自动检查未通过，可查看详情或勾选发起修改。'),
        environmentErrorNote: text('The automated check could not start because of the environment, so this requirement is neither passed nor failed. Open the details below and fix the environment, then run the check again.', '检查因环境异常未能启动，请修复环境后重跑。'),
        filesOnlyNote: text('This run changed a file the criterion names. A changed file is not a check, so it does not count as passed.', '已改动相关文件，但未经自动检查验证。'),
        notLinkedNote: text('This requirement does not name an automated check or changed file, so the system cannot verify it automatically. Please check it yourself.', '未关联自动检查，请人工核对效果。'),
        boundNotRunNote: text('Automated check commands are linked to this requirement, but they have not run yet, so it is not counted as passed.', '已绑定检查命令，本次运行尚未执行。'),
        exitCodeOkHint: text('(normal)', '（正常）'),
        exitCodeFailHint: text('(error)', '（报错）'),
        plainTokens: {
          testCommand: text('automated tests', '自动化测试'),
          buildCommand: text('build or code check', '构建或代码检查'),
          apiCall: text('API request', '后台接口'),
          file: text('file', '相关文件'),
          command: text('automated check', '自动检查命令'),
        },
        boundCommands: text('Bound commands:', '已绑定命令：'),
        proposalAwaiting: text('Model proposal, awaiting confirmation', '模型提议，等待确认'),
        confirmBinding: text('Confirm this binding', '确认绑定'),
        confirmFailed: text('Could not confirm this binding.', '绑定确认失败。'),
        tickRow: (index: number) =>
          locale === 'en' ? `Select criterion ${index} for rework` : `勾选第 ${index} 条发起返工`,
        requestChangesForTicked: text('Request changes for the ticked criteria', '针对勾选条件要求修改'),
        changeNoteHeader: text('Criteria to address:', '需处理的验收条件：'),
        runLevelFiles: text('Run-level changed files', '运行级改动文件'),
        runLevelFilesNote: text('Files changed in this run that no acceptance criterion above named directly.', '以下文件在本次运行中被改动，但未在上方验收条件中明确提及。'),
        noRunLevelFiles: text('None.', '无。'),
        openTask: (taskId: string) =>
          locale === 'en' ? `Task ${taskId}` : `任务 ${taskId}`,
        receipts: (count: number) =>
          locale === 'en' ? `Receipts (${count})` : `回执（${count}）`,
        files: text('Files:', '文件：'),
        runLevel: text('Run-level receipts', '运行级回执'),
        runLevelNote: text('These automated checks ran during this run, but no single requirement above named them directly. They are listed here for reference.', '本次已执行、但未直接关联具体验收条件的检查。'),
        noRunLevel: text('None.', '无。'),
        noCriteria: text('The blueprint of this run has no numbered acceptance criteria.', '本次运行蓝图中无编号验收条件。'),
        noRfc: text('The blueprint saved with this run could not be read, so there are no rows.', '未能读取本次运行保存的蓝图，无法列出验收条件。'),
        noReceiptsAtAll: text('This run recorded no gate receipts. Nothing here counts as passed.', '本次运行无门禁检查记录，所有条件均需人工核对。'),
        loading: text('Loading the evidence...', '正在读取证据…'),
        failed: text('Could not load the evidence.', '证据加载失败。'),
        retry: text('Try again', '重试'),
      },
      dock: {
        aria: text('Run activity', '运行动态'),
        expand: text('Expand', '展开'),
        collapse: text('Collapse', '收起'),
        noEvents: text('No events yet', '暂无事件'),
        tabsAria: text('Run activity views', '运行动态视图'),
        tabs: {
          timeline: text('Timeline', '时间线'),
          terminal: text('Model calls', '模型调用'),
          gates: text('Gates', '门禁'),
          relay: text('Relay', '接力泳道'),
        } satisfies Record<'timeline' | 'terminal' | 'gates' | 'relay', string>,
        timelineLimit: (limit: number) =>
          locale === 'en' ? `Shows the latest ${limit} events only` : `只显示最近 ${limit} 条事件`,
        terminalNote: (limit: number) =>
          locale === 'en' ? `Calls from the latest ${limit} events only` : `只含最近 ${limit} 条事件里的调用`,
        noCalls: text('No model calls among these events', '当前事件中无模型调用'),
        output: text('Output', '输出'),
        prompt: text('Prompt', '提示词'),
        viewMarkdown: text('Formatted', '排版'),
        viewRaw: text('Raw', '原文'),
        viewModeAria: text('Output display mode', '输出显示模式'),
        gatesNote: text('Gate checks from this run', '本次运行的门禁结果'),
        gatesFailed: text('Could not load the gate receipts.', '门禁回执加载失败。'),
        relayNote: text('Model call timeline', '各模型调用时间线'),
        relayFailed: text('Could not load the relay timeline.', '无法加载接力泳道时间线。'),
        enterSignOff: text('Go to sign-off', '进入验收'),
        signOffNotReady: text('Available once the run is ready for sign-off.', '运行到达验收阶段后才能进入。'),
        actionBusy: text('The run is updating. Try again in a moment.', '运行状态正在更新，请稍后再试。'),
        newestEvent: (count: number) =>
          locale === 'en' ? `Go to the latest event, ${count} new` : `回到最新事件，新增 ${count} 条`,
      },
      signOff: {
        ...signOffSummaryMessages(locale),
        /** The code changes of the run on the sign-off page, and line notes on them. */
        diff: {
          title: text('Code changes', '代码改动'),
          fileCount: (count: number) =>
            locale === 'en' ? `${count} ${count === 1 ? 'file' : 'files'}` : `${count} 个文件`,
          lineCounts: (additions: number, deletions: number) =>
            locale === 'en' ? `${additions} ${additions === 1 ? 'line' : 'lines'} added, ${deletions} ${deletions === 1 ? 'line' : 'lines'} removed` : `增加 ${additions} 行，删除 ${deletions} 行`,
          noChanges: text('This run made no code changes.', '本轮没有代码改动。'),
          unavailable: {
            legacy_run: text('This run was started by an older version, so its code changes cannot be shown here.', '本次运行由旧版本发起，暂不支持在此展示代码改动。'),
            no_result: text('This run has no finished result yet, so there are no code changes to show.', '本次运行尚未生成最终结果，暂无代码改动可展示。'),
            commits_missing: text('Commits from this run are no longer in the repository, so code changes cannot be shown.', '仓库中未找到本次运行的提交记录，无法展示代码改动。'),
          },
          loadError: text('Could not load code changes. You can still see the full list of changed files below.', '无法加载代码改动，但下方仍显示完整的改动文件列表。'),
          viewLabel: text('View', '查看方式'),
          viewPriority: text('By priority', '按优先级'),
          viewTask: text('By task', '按任务'),
          /** `title` may be empty; then only the ID shows. The same holds for the reasons below. */
          milestoneHeading: (milestoneId: string, title: string) =>
            locale === 'en' ? `Milestone ${planItemEn(milestoneId, title)}` : `里程碑 ${planItemZh(milestoneId, title)}`,
          taskHeading: (taskId: string, title: string) =>
            locale === 'en' ? `Task ${planItemEn(taskId, title)}` : `任务 ${planItemZh(taskId, title)}`,
          milestoneFixes: text('Milestone fixes', '里程碑修复'),
          otherChanges: text('Other changes', '其他改动'),
          reasons: {
            reviewFlaggedTask: (taskId: string, title: string) =>
              locale === 'en' ? `Flagged in review: task ${planItemEn(taskId, title)}` : `评审标记：任务 ${planItemZh(taskId, title)}`,
            reviewFlaggedMilestone: (milestoneId: string, title: string) =>
              locale === 'en' ? `Flagged in review: milestone ${planItemEn(milestoneId, title)}` : `评审标记：里程碑 ${planItemZh(milestoneId, title)}`,
            reworkedTask: (taskId: string, title: string) =>
              locale === 'en' ? `Reworked: task ${planItemEn(taskId, title)}` : `返修：任务 ${planItemZh(taskId, title)}`,
            reworkedMilestone: (milestoneId: string, round: number, title: string) =>
              locale === 'en' ? `Reworked: milestone ${planItemEn(milestoneId, title)}, round ${round}` : `返修：里程碑 ${planItemZh(milestoneId, title)}，第 ${round} 轮`,
            coreTask: (taskId: string, title: string) =>
              locale === 'en' ? `Core task: ${planItemEn(taskId, title)}` : `核心任务：${planItemZh(taskId, title)}`,
            docs: text('Docs or generated', '文档或生成文件'),
            test: text('Tests', '测试'),
            routine: text('Routine', '常规改动'),
          },
          binary: text('Binary file. Its content is not shown.', '二进制文件，不显示内容。'),
          noHunks: text('No text changes to show (for example, only file permissions changed).', '无文本内容改动（可能仅变更了文件权限）。'),
          deferred: text('This file has many changes, so its content is hidden by default.', '该文件改动较多，默认折叠。'),
          loadFull: text('Load changes', '加载改动'),
          loadingFull: text('Loading...', '正在加载…'),
          loadFailed: text('Could not load changes for this file.', '无法加载该文件的改动。'),
          retry: text('Try again', '重试'),
          truncated: text('This file is too long. Only the first part is shown.', '该文件较长，仅展示前段内容。'),
          lineClipped: text('line too long, clipped', '此行过长，已截断'),
          annotateLineNew: (line: number) =>
            locale === 'en' ? `Add a note on line ${line} (after the change)` : `为改后第 ${line} 行添加批注`,
          annotateLineOld: (line: number) =>
            locale === 'en' ? `Add a note on line ${line} (before the change)` : `为改前第 ${line} 行添加批注`,
          /** Read out on a line that a note covers. */
          lineAnnotated: text('Has a note', '该行已有批注'),
          rangeNew: (start: number, end: number) =>
            locale === 'en' ? `${start === end ? `Line ${start}` : `Lines ${start}-${end}`} (after the change)` : `${start === end ? `第 ${start} 行` : `第 ${start}-${end} 行`}（改后）`,
          rangeOld: (start: number, end: number) =>
            locale === 'en' ? `${start === end ? `Line ${start}` : `Lines ${start}-${end}`} (before the change)` : `${start === end ? `第 ${start} 行` : `第 ${start}-${end} 行`}（改前）`,
          noteLabel: text('Your note', '批注'),
          save: text('Save note', '保存批注'),
          cancel: text('Cancel', '取消'),
          edit: text('Edit', '编辑'),
          remove: text('Delete', '删除'),
          charCount: (count: number, limit: number) =>
            locale === 'en' ? `${count}/${limit} characters` : `${count}/${limit} 个字符`,
          notesTitle: (count: number) =>
            locale === 'en' ? `Line notes (${count})` : `逐行批注（${count}）`,
          notesHint: text('Click a line number to add a note. To select multiple lines, hold Shift and click another line number in the same column (before or after) within the same change block.', '点击行号添加批注，按住 Shift 点击同侧另一行号可多选。'),
          /** In the action bar next to the note count: approving does not send the notes. */
          notesApproveHint: text('Notes are sent only with a change request. Approving does not include them.', '批注仅在要求修改时随意见提交，批准合并时不会附带。'),
          noteOptional: text('Describe the overall change (optional when you have line notes)', '填写总体修改意见（已有批注时可选）'),
          /** In the open revise box: the line notes are sent along with the change request. */
          notesIncluded: (count: number) =>
            locale === 'en' ? `Your ${count} line ${count === 1 ? 'note' : 'notes'} will be sent with this change request.` : `已附带 ${count} 条逐行批注，将随修改意见一同提交。`,
          storageUnavailable: text('Cannot save locally. Unsubmitted notes will be lost if you refresh or close this page.', '无法暂存到本机，刷新或关闭页面后未提交的批注会丢失。'),
          limitCount: (limit: number) =>
            locale === 'en' ? `You have reached the ${limit}-note limit. Delete a note before adding another.` : `批注已达 ${limit} 条上限，请先删除一条再添加。`,
          limitText: (limit: number) =>
            locale === 'en' ? `A note can be at most ${limit} characters.` : `一条批注最多 ${limit} 个字符。`,
          limitCompiled: (limit: number) =>
            locale === 'en' ? `All notes together exceed ${limit} characters, so the change request cannot be sent. Shorten or delete some notes.` : `全部批注总计超过 ${limit} 个字符，请精简后再提交。`,
        },
      },
      errors: {
        dirtyWorkingTree: text('The working tree has uncommitted changes (dirty working tree). Commit or stash them, then try again.', '工作区有未提交改动，请先提交或暂存（git stash）后重试。'),
        notReadyForFinalGate: text('This run is not waiting for final sign-off anymore. Refresh to see its latest status.', '当前运行已不在等待验收阶段，请刷新查看最新状态。'),
        rollbackRequiresCompleted: text('Rollback is available only right after a merge approval.', '只有在刚批准并合并后才能执行回滚。'),
        rollbackMovedPastMerge: text('Your main branch already has newer commits after this merge, so automatic rollback stopped safely.', '主分支已有后续提交，无法自动回滚。'),
        emptyReviseNote: text('Please write a short note telling the team what to change.', '请先填写需要修改的内容。'),
        requestTimedOut: text('The request got no answer in time.', '请求超时，未收到响应。'),
      },
      route: {
        unknownRun: (shortId: string) =>
          locale === 'en' ? `Run ${shortId} was not found in this workspace.` : `当前工作区未找到运行 ${shortId}。`,
      },
      labLineup: {
        notice: text('Lineup from the Lab - this run only', '已套用实验室阵容（仅限本次运行）'),
        waiting: text('A Lab lineup is ready and will apply to your next blueprint.', '已准备来自工作流实验室的阵容，将在下一个蓝图中应用。'),
        discard: text('Discard Lab lineup', '丢弃实验室阵容'),
        kept: (roles: string) =>
          locale === 'en' ? `Kept current selection for unavailable roles: ${roles}.` : `以下不可用角色保留了当前选择：${roles}。`,
      },
      timeMachine: {
        title: text('Revision history (pick one to roll back)', '修订历史（点选一版可回退）'),
        afterRollback: text('After the rollback this run will be paused.', '回退后本次运行会变为「已暂停」。'),
        railAria: text('Run lineage targets', '运行谱系回退目标'),
        kinds: {
          original_base: text('Original base before all revisions', '全部修订前的原始基线'),
          previous_revision: text('Previous revision result', '上一版修订结果'),
          pre_merge: text('Base branch before merge', '合并前的基准分支'),
          middle: text('Earlier ancestor revision', '更早的祖先修订'),
          current: text('Current revision', '当前修订'),
          child: text('Newer child revision', '更新的子修订'),
        },
        reasons: {
          middle: text('Only the immediate parent revision or the original base can be restored directly.', '仅支持直接回退到紧邻的上一版修订或最初的原始基线。'),
          current: text('This is the revision currently shown.', '当前正在查看该修订。'),
          newer: text('This is a newer child revision.', '该项为后续产生的新修订。'),
          merged: text('Already merged; only undoing the merge on the base branch is available.', '改动已合并，目前仅支持撤销基准分支上的合并提交。'),
          not_settled: text('Wait until this run settles at Sign-Off or Paused before rolling back.', '请等待运行进入待验收或已暂停状态后再执行回退。'),
          base_moved: text('The base branch has new commits past this merge; automatic undo is disabled.', '基准分支已有更新的提交，自动撤销合并已停用。'),
          read_only: text('This run is read-only and cannot be rolled back here.', '当前运行为只读状态，不支持回退。'),
          sha_missing: text('Commit SHA was not recorded for this target.', '该目标未记录提交哈希，无法回退。'),
        },
        previewTitle: text('Rollback preview', '回退预览'),
        branch: text('Branch to move', '将移动的分支'),
        fromSha: text('Current commit', '当前提交'),
        toSha: text('Restore to commit', '恢复到提交'),
        dropped: text('Dropped', '将被丢弃'),
        kept: text('Kept', '将被保留'),
        droppedMergeOnly: text('Merge commit on the base branch only', '仅丢弃基准分支上的合并提交'),
        keptBranchAndResult: text('Run branch and its result commit', '保留运行分支及其结果提交'),
        keptParentChain: text('Parent revision result and earlier commits', '保留上一版修订结果及更早提交'),
        keptBaseCommit: text('Original base commit', '保留最初的原始基线提交'),
        rfcTitle: text('Blueprint comparison', '蓝图快照对比'),
        currentRfc: text('Current revision blueprint', '当前修订蓝图'),
        targetRfc: text('Target revision blueprint', '目标修订蓝图'),
        rfcLoading: text('Loading saved blueprint snapshots...', '正在加载已保存的蓝图快照...'),
        rfcIdentical: text('Both revisions saved the same blueprint text.', '两版修订保存的蓝图内容完全相同。'),
        rfcMissing: text('No saved blueprint snapshot was found for this run.', '未找到该运行保存的蓝图快照。'),
        rfcNoneForBase: text('The original base predates this run chain and has no blueprint snapshot.', '原始基线早于当前运行链，无对应蓝图快照。'),
        rfcSameRevision: text('Undoing the merge keeps the same revision blueprint.', '撤销合并仍处于同一版修订，蓝图无变化。'),
        rfcError: text('Could not load the blueprint snapshot.', '无法读取蓝图快照。'),
        rfcTruncated: text('Snapshot truncated to the maximum preview size.', '快照超出预览上限，已截断显示。'),
        onlyInCurrent: text('Lines only in current revision', '仅当前修订包含的行'),
        onlyInTarget: text('Lines only in target revision', '仅目标修订包含的行'),
      },
      inbox: inboxMessages(locale),
      briefing: briefingMessages(locale),
      swimlanes: {
        aria: text('Model relay swimlanes', '模型接力泳道'),
        unknownModel: text('Unknown model', '未知模型'),
        openEnded: text('End not recorded', '未记录结束时间'),
        duration: (sec: string) =>
          locale === 'en' ? `Duration: ${sec}` : `耗时：${sec}`,
        callsSummary: (calls: number, models: number) =>
          locale === 'en' ? `${calls} call(s) across ${models} model lane(s)` : `共 ${models} 条模型泳道、${calls} 次调用`,
      },
      liveOutput: {
        title: text('Live output', '实时输出'),
        regionAria: text('Live output of the model call', '模型调用的实时输出'),
        raw: text('Raw output', '原始输出'),
        backToLatest: text('Back to latest', '回到最新'),
        noCall: text('No model call has started here yet.', '暂无模型调用。'),
        unavailable: text('This call has no live output.', '本次调用无实时输出。'),
        waiting: text('The call is running but has printed nothing yet. Some tools only print when they finish.', '运行中，暂无输出（部分工具仅在结束时输出）'),
        receiving: text('Receiving events. Waiting for text or a tool call.', '已收到模型事件，正在等待正文或工具调用。'),
        ended: text('This call has ended.', '本次调用已结束。'),
        capped: text('The output is too long. The rest was not recorded.', '输出过长，后续内容已截断'),
        earlierOmitted: text('Earlier output is not shown.', '较早的输出已省略。'),
      },
      /** How much work an open decision holds up; at least one of the three counts is above zero. */
      blockedScope: locale === 'en'
        ? (inMilestone: number, laterMilestones: number, laterTasks: number) => {
          const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? '' : 's'}`;
          const later = laterMilestones > 0
            ? `${count(laterMilestones, 'later milestone')}${laterTasks > 0 ? ` with ${count(laterTasks, 'task')}` : ''}`
            : laterTasks > 0 ? count(laterTasks, 'later task') : '';
          const here = inMilestone > 0 ? `${count(inMilestone, 'task')} in this milestone` : '';
          return `Holds up ${[here, later].filter(Boolean).join(', plus ')}.`;
        }
        : (inMilestone: number, laterMilestones: number, laterTasks: number) => {
          const here = inMilestone > 0 ? `阻塞本里程碑 ${inMilestone} 个任务` : '';
          const later = [laterMilestones > 0 ? `${laterMilestones} 个里程碑` : '', laterTasks > 0 ? `${laterTasks} 个任务` : '']
            .filter(Boolean).join('、');
          return [here, later ? `后续还有 ${later}等待执行` : ''].filter(Boolean).join('，');
        },
      quota: {
        sectionTitle: text('Provider Quotas', '服务商配额'),
        pillReset: (provider: string, clock: string) =>
          locale === 'en' ? `${provider}: resets ${clock}` : `${provider} ${clock} 重置`,
        pillCooldown: (provider: string, remaining: string) =>
          locale === 'en' ? `${provider}: cooldown ${remaining}` : `${provider} 冷却剩余 ${remaining}`,
        pillBilling: (provider: string) =>
          locale === 'en' ? `${provider}: credit exhausted` : `${provider} 额度耗尽`,
        drawerWaitingReset: (provider: string, remaining: string, clock: string) =>
          locale === 'en' ? `${provider} waiting for quota reset in ${remaining} (at ${clock}); auto-resumes then, or switch model above.` : `${provider} 冷却中，剩余 ${remaining}（预计 ${clock} 重置，也可在上方换模型继续）`,
        drawerCooldown: (provider: string, remaining: string) =>
          locale === 'en' ? `${provider} rate-limited; retrying in ${remaining}.` : `${provider} 限流冷却中，剩余 ${remaining} 后自动重试。`,
        drawerBilling: (provider: string) =>
          locale === 'en' ? `${provider} credit or monthly cap exhausted; top up or switch provider.` : `${provider} 余额或月度硬上限已耗尽，请充值或改派其他服务商。`,
      },
      remoteAccess: {
        groupTitle: text('Remote & Mobile Access', '远程与手机访问'),
        groupNote: text('Pair your phone over Tailscale, an HTTPS tunnel, or approved LAN access.', '通过 Tailscale、HTTPS 隧道或经确认的局域网在手机端配对使用 Studio。'),
        enableLabel: text('Enable remote authentication', '开启远程访问认证'),
        enableDesc: text('Remote devices must pair with a one-time code. This browser stays signed in.', '开启后，外部设备需扫码配对才能访问，当前浏览器保持登录。'),
        enableHintDesktop: text('Once enabled, reopen Studio in other browsers on this computer using the VibeBaton Studio launcher.', '开启后，这台电脑上的其他浏览器需要通过 VibeBaton Studio 启动器重新打开 Studio。'),
        loopbackBindNote: (port: number) =>
          locale === 'en' ? `Studio is currently bound to 127.0.0.1:${port}. Use a local tunnel (e.g. Cloudflare Tunnel) or restart with baton ui --host 0.0.0.0 --port ${port} for Tailscale/LAN.` : `当前仅监听本机 127.0.0.1:${port}（走本机隧道无需重启）。若需 Tailscale 或局域网直连，请改用 baton ui --host 0.0.0.0 --port ${port} 启动。`,
        plaintextLanLabel: text('Allow plaintext LAN HTTP', '允许局域网明文 HTTP 访问'),
        plaintextLanWarning: text('Unencrypted HTTP on local Wi-Fi can expose pairing codes and cookies to sniffers. Tailscale or HTTPS tunnels are recommended.', '局域网明文 HTTP 存在配对码与会话泄露风险，建议优先使用 Tailscale 或 HTTPS 隧道。'),
        remoteFinalizeLabel: text('Allow approving final merge from mobile', '允许手机端批准合并'),
        remoteFinalizeWarning: text('Disabled by default so mobile only approves run decisions, retries, or revision requests. Mobile shows the target branch and candidate commit before approval; confirm again if the target changes.', '默认关闭。关闭后，手机端仅可查看进度、处理卡点、换模型重试或提修改意见，不能直接合并。手机端批准前会显示目标分支与候选提交；目标变化时需重新确认。'),
        urlLabel: text('Address encoded in QR link', '二维码访问地址'),
        urlCustom: text('Custom address', '自定义地址'),
        urlPlaceholder: text('https://studio.example.com', '示例：https://studio.example.com'),
        generateQr: text('Generate Phone Pairing QR', '生成手机配对二维码'),
        generatingQr: text('Generating QR...', '正在生成二维码…'),
        qrTitle: text('Scan with Phone Camera', '使用手机扫码配对'),
        qrExpires: (remaining: string) =>
          locale === 'en' ? `One-time code expires in ${remaining}` : `一次性配对码将在 ${remaining} 后失效`,
        qrExpired: text('Pairing code expired; generate a new QR code.', '配对码已过期，请重新生成。'),
        manualCodeLabel: text('One-time code', '一次性配对码'),
        copyLink: text('Copy pairing link', '复制配对链接'),
        copiedLink: text('Copied', '已复制'),
        devicesTitle: (count: number) =>
          locale === 'en' ? `Paired devices (${count})` : `已配对设备（${count} 台）`,
        noDevices: text('No paired mobile sessions.', '暂无已配对的远程设备。'),
        desktopSessionTag: text('This computer', '这台电脑'),
        currentSessionTag: text('Current', '当前'),
        revokeAll: text('Revoke all devices', '全部吊销下线'),
        revokeAllHint: text('Only phones will be signed out. Desktop sessions stay active.', '「全部吊销下线」只会吊销手机会话。'),
        revokeAllConfirm: (count: number) => locale === 'en'
          ? `Sign out ${count} ${count === 1 ? 'phone' : 'phones'}? They lose access right away and must scan a new code to pair again. Runs are not affected.`
          : `吊销 ${count} 台手机？它们会立刻断开，要重新扫码配对才能再用。运行不受影响。`,
        revokeAllConfirmAction: text('Revoke all', '确认吊销'),
        revokeAllCancel: text('Cancel', '取消'),
        revokeOne: text('Revoke', '移除'),
        cannotRevokeCurrent: text('This is the session this window is using, so it cannot be removed here.', '这是当前窗口正在使用的会话，不能在这里移除。'),
        desktopOnlyNote: text('Remote access settings can only be changed on desktop localhost.', '远程访问设置仅限在本机桌面端修改。'),
        loginTitle: text('Pair This Device', '手机端扫码配对'),
        loginSubtitle: text('Enter the 12-character one-time code from VibeBaton Desktop Settings -> Phone and remote.', '请输入桌面端「设置 → 手机与远程」中显示的一次性 12 位配对码。'),
        desktopUseHereTitle: text('Use on this computer', '在这台电脑上使用'),
        desktopUseHereBody: text('Reopen Studio from the VibeBaton Studio launcher or run baton open in a terminal.', '请从 VibeBaton Studio 启动器重新打开 Studio，或在终端运行 baton open。'),
        desktopCodeExpired: text('This code has expired. Please reopen Studio.', '口令已失效，请重新打开 Studio。'),
        plaintextBlocked: text('Plaintext LAN HTTP is disabled. Connect via Tailscale / HTTPS tunnel, or enable plaintext LAN in Desktop Settings.', '局域网明文 HTTP 访问已禁用。请改用 Tailscale / HTTPS 隧道，或在桌面端设置中勾选允许明文局域网。'),
        codeLabel: text('Pairing code', '一次性配对码'),
        codePlaceholder: text('XXXX-XXXX-XXXX', '输入配对码，如 XXXX-XXXX-XXXX'),
        loginButton: text('Unlock Studio', '解锁 Studio'),
        pairingInProgress: text('Verifying pairing code...', '正在验证配对码…'),
        invalidCode: text('Pairing code is invalid or expired. Generate a fresh code on desktop.', '配对码无效或已过期，请在桌面端重新生成。'),
        rateLimited: (seconds: number) =>
          locale === 'en' ? `Too many failed attempts. Wait ${seconds}s before trying again.` : `尝试失败次数过多，请等待 ${seconds} 秒后再试。`,
        mobileStatusTitle: text('Run Status', '运行状态'),
        mobileInboxTitle: text('Action Required', '待办决策与恢复'),
        mobileProgressTitle: text('Live Progress', '实时进展'),
        mobileSignOffTitle: text('Final Sign-Off', '验收'),
        mobileOutputHeading: text('Latest Model Output', '最新模型实时输出'),
        mobileEventsHeading: text('Timeline Events', '关键时间线事件'),
        mobileNoOutput: text('No active call output yet.', '当前暂无运行中输出。'),
        mobileDiffHeading: (count: number) =>
          locale === 'en' ? `Changed files (${count}, sorted by risk)` : `改动文件（共 ${count} 个，按风险排序）`,
        mobileShowDiff: text('Show diff', '展开改动'),
        mobileHideDiff: text('Hide diff', '收起'),
        mobileDiffUnavailable: text('Code diff is unavailable for this run.', '当前运行暂不支持查看代码差异。'),
        mobileRemoteFinalizeDisabled: text('Final merge approval from mobile is disabled in Desktop Settings. Review here or switch to Desktop to merge.', '未开启手机端合并权限。可先提交修改意见，或返回桌面端批准合并。'),
        mobileSignOut: text('Lock', '锁定退出'),
        mobileDecisionNote: text('Optional note for the team', '附言（可选）'),
        mobileRetryNote: text('Hint for retry', '重试提示（可选）'),
        mobileModelLabel: text('Retry model', '改用模型重跑'),
        mobileRetryButton: text('Retry run', '重新运行'),
        mobileApproveMerge: text('Approve & merge in background', '批准并在后台合并'),
        mobileApproveMergeInto: (branch: string) => text(`Merge into ${branch}`, `合并到 ${branch}`),
        mobileMergeProject: text('Project', '项目'),
        mobileMergeBranch: text('Target branch', '目标分支'),
        mobileMergeCommit: text('Candidate commit', '候选提交'),
        mobileMergeUnknown: text('This run has no recorded target branch or candidate commit. Check it on Desktop before merging.', '此运行缺少目标分支或候选提交，请回桌面端核对后再合并。'),
        mobileMergeLoadFailed: text('Could not load the merge target. Retry before merging.', '无法读取合并目标，请重试后再合并。'),
        mobileMergeRetry: text('Retry', '重试'),
        mobileMergeDrifted: text('The merge target changed. Check the new branch and candidate commit, then confirm again.', '合并目标已变化，请核对新的目标分支和候选提交后重新确认。'),
        mobileReviseButton: text('Request changes', '要求修改'),
        mobileRevisePlaceholder: text('Describe what needs to change before merging...', '填写需要调整的问题…'),
        mobileNoActiveRun: text('No run selected yet. Start one on desktop or pick a recent run above.', '当前未选中运行，请在顶部选择历史运行或在桌面端启动。'),
        mobileDesktopSettings: text('Settings', '设置'),
        mobileRunLoading: text('Loading this run...', '正在加载这次运行…'),
        mobileRunLoadFailed: text('Could not load this run.', '没能加载这次运行。'),
        mobileReconnecting: text('Connection lost. Reconnecting...', '连接已断开，正在重连…'),
        mobileRunSelect: text('Choose a run', '选择运行'),
        mobileTasksLabel: text('Tasks', '任务进度'),
        mobileElapsedLabel: text('Elapsed', '总耗时'),
        mobileCostLabel: text('Cost', '费用'),
        mobileRunIdLabel: text('Run ID', '运行编号'),
        mobileRequestedFiles: text('Files it asks to change', '申请改动的文件'),
        mobileMergeConfirmTitle: (branch: string) => text(`Merge into ${branch}?`, `合并到 ${branch}？`),
        mobileMergeConfirmBody: (branch: string) => text(
          `The run's result below goes into ${branch} of this project. If ${branch} has moved on since the run started, it is integrated and checked again first.`,
          `下面是这次运行的结果，会合并到本项目的 ${branch} 分支。如果 ${branch} 在运行期间有新提交，会先整合并重跑检查，通过后才合并。`,
        ),
        mobileMergeConfirm: text('Merge', '确认合并'),
        mobileMergeCancel: text('Cancel', '取消'),
        mobileMergeFailed: text('Nothing was merged', '没有合并'),
        mobileDirtyTitle: text('Nothing was merged: the project has uncommitted changes', '没有合并：项目里有未提交的改动'),
        mobileDirtyBody: text(
          'Merging could overwrite these files. Commit or stash them on your computer, then approve again.',
          '合并可能覆盖这些文件。请先在电脑上提交或暂存，再回来批准。',
        ),
        mobileMoreFiles: (count: number) => text(`and ${count} more`, `另有 ${count} 个文件`),
      },
    },
    lab: {
      reviewSeparation: {
        title: text('Review separation', '评审职责分离'),
        upstreamWriters: text('Upstream writers', '上游编写节点'),
        notEvaluated: text('Not evaluated', '未评估'),
        unrestricted: text('Unrestricted', '不限制'),
        unknown: text('Insufficient model information', '模型信息不足'),
        conflict: text('Review conflict', '评审冲突'),
        ok: text('Separated', '已分离'),
      },
      banner: text('Lab: design and rehearse workflows here. Nothing actually runs or touches your project files.', '实验室：用于设计与推演工作流，不会实际执行或改动项目文件。'),
      launchWithLineup: text('Use this lineup in Blueprint', '使用该阵容创建蓝图'),
    },
    projectDefaults: projectDefaultsMessages(locale),
    glossary: {
      loading: text('Loading glossary...', '正在加载术语…'),
      loadFailed: text('Could not load glossary.', '术语加载失败。'),
      retry: text('Retry', '重试'),
      open: text('Glossary', '术语表'),
      title: text('Glossary', '术语表'),
      all: text('All', '全部'),
      close: text('Close', '关闭'),
      search: text('Search terms...', '搜索术语…'),
      plain: text('In plain words', '通俗解读'),
      pro: text('Technical detail', '技术定义'),
      related: text('Related terms', '相关术语'),
      gotIt: text('Got it, stop marking', '已知晓，不再标出'),
      empty: text('No matching terms.', '无匹配术语。'),
    },
  };
}

export type Messages = ReturnType<typeof messages>;

export const MESSAGES: Record<Locale, Messages> = {
  en: messages('en'),
  zh: messages('zh'),
};
