import type { RunRoute } from '../../lib/hashRoute';

export function recoveryRoute(runId: string, workspacePath?: string): RunRoute {
  return { view: 'run', runId, stage: 'build', workspacePath, location: 'run.build.failure', params: { panel: 'failure' } };
}

export const recoveryCopy = {
  zh: {
    title: '修复并继续', later: '稍后处理', advanced: '进阶操作', choose: '选一种处理办法', details: '证据、路径与费用', cost: '费用', unknown: '未知',
    problem: '停在何处', preserved: '保留的成果', next_step: '下一步', authorization: '授权范围',
    ready: '方案已就绪', accepted: '已受理', waiting: '等待中', resumed: '已重新派发', blocked: '受阻', completed: '已完成',
    desktop: '在桌面端处理', loading: '正在核对方案…', sending: '正在提交…', refresh: '刷新方案',
    changed: '方案已变化，请重新核对。', unavailable: '无法确认当前方案，请刷新。', workspace: '请返回原工作区并重新打开运行。',
    legacy: '未找到恢复方案，请核对原始故障后手动处理。',
  },
  en: {
    title: 'Repair and continue', later: 'Later', advanced: 'Advanced options', choose: 'Choose how to proceed', details: 'Evidence, paths and cost', cost: 'Cost', unknown: 'Unknown',
    problem: 'Stopped at', preserved: 'Work preserved', next_step: 'Next step', authorization: 'Authorization',
    ready: 'Ready', accepted: 'Accepted', waiting: 'Waiting', resumed: 'Dispatched again', blocked: 'Blocked', completed: 'Completed',
    desktop: 'Handle on desktop', loading: 'Checking plan…', sending: 'Submitting…', refresh: 'Refresh plan',
    changed: 'The plan changed. Review it again.', unavailable: 'Unable to confirm the current plan. Refresh to check.',
    workspace: 'Return to the original workspace and reopen the run.', legacy: 'No plan found. Review the original failure before acting manually.',
  },
};

/** Translate only server-authored instructions. Keep IDs, paths and raw evidence verbatim. */
const instructions = new Map([
  ['沿用原运行授权、额度和验收要求。', 'The original permissions, usage limits and sign-off requirements still apply.'],
  ['运行已完成。', 'The run is complete.'],
  ['配置无法重新加载，请修复项目配置后刷新。', 'Could not reload the project settings. Correct them and refresh.'],
  ['运行已归档、替代或正在停止，请查看原记录。', 'This run was archived, superseded or is stopping. Check the original record.'],
  ['请先处理待办中的认证、授权或验收请求。', 'Resolve pending sign-in, permission or sign-off requests first.'],
  ['请核对累计用量并明确调整额度后再继续。', 'Check total usage and confirm a new limit before continuing.'],
  ['已重新派发，请查看运行进度。', 'Work has been dispatched again. Check the run for progress.'],
  ['等待执行事件。', 'Waiting for execution to start.'],
  ['等待守护进程接管。', 'Waiting for the background process to take over.'],
  ['运行已暂停，请核对原因后手动继续。', 'The run is paused. Check why, then resume it manually.'],
  ['请保留现场，检查基准并提交接管目录中的修改后再交还。', 'Keep your work. Check the baseline and commit changes in the takeover directory before handing back.'],
  ['请核实已开始的隔离修复和接管目录，再受控交还。', 'Check the repair in its isolated copy and the takeover directory before handing back.'],
  ['派发中断，继续已登记的工作。', 'Dispatch was interrupted. Resume the work already registered.'],
  ['请检查当前运行状态。', 'Check the current run status.'],
  ['交还已提交的修改，按原归属和门禁验证。', 'Hand back committed changes for verification under the original ownership and checks.'],
  ['请核对接管分支与基准，保留现场并完成提交后交还。', 'Verify the takeover branch and baseline. Keep your work and commit it before handing back.'],
  ['请核实集成提交，在隔离副本中接续并重新验收。', 'Verify the integration commit, continue in an isolated copy and repeat acceptance checks.'],
  ['缺少可信基准，请保留原目录，核实提交后在副本中接续并重新验证。', 'No trusted baseline. Keep the original directory, verify the commit and recheck the work in a copy.'],
  ['请完成服务商认证，再从进阶操作重试。', 'Sign in to the provider, then retry under Advanced options.'],
  ['请核对服务商额度及备用阵容，再从进阶操作重试。', 'Check the provider quota and fallback lineup, then retry under Advanced options.'],
  ['只读诊断进行中。', 'Read-only diagnosis in progress.'],
  ['按原阵容及备用顺序重试失败任务并验证。', 'Retry and verify the failed tasks using the original lineup and fallback order.'],
  ['只读诊断，按已有授权重试失败任务并验证。', 'Run a read-only diagnosis, then retry and verify failed tasks with existing permissions.'],
  ['请核对诊断和修复记录，选择人工重试、调整授权或接管。', 'Check the diagnosis and repair history, then retry manually, adjust permissions or take over.'],
  ['请核对测试文件的归属和授权，确认后再扩展范围。', 'Confirm ownership and permissions for the test file before expanding the scope.'],
  ['请在进阶操作中确认新的门禁时限。', 'Confirm the new check time limit under Advanced options.'],
  ['重试失败任务并执行原验证命令。', 'Retry failed tasks and run the original verification commands.'],
  ['已受理，等待运行事件。', 'Accepted. Waiting for an event from the run.'],
  ['已受理，正在只读诊断。', 'Accepted. Read-only diagnosis in progress.'],
  ['启动受阻，请刷新并核对待办。', 'Could not start. Refresh and check pending requests.'],
  ['请先核实本轮未解决的问题、修复范围及在途派发。', 'Check unresolved issues, repair scope and work already in progress first.'],
  ['普通返工次数已用完，请由获授权的接管者处理。', 'No automatic repairs remain. An authorized operator must take over.'],
  ['集成基准已变动，请核实交付记录。', 'The integration baseline changed. Verify the delivery record.'],
  ['请先确认可用的里程碑修复执行者。', 'Confirm an available worker for the milestone repair first.'],
  ['计划文件无法核实。', 'Could not verify the plan file.'],
  ['仅限已授权的问题、文件和操作', 'Only approved issues, files and operations are in scope.'],
  ['请先检查接管目录和分支，保留现场修改。', 'Check the takeover directory and branch first. Keep local changes.'],
  ['缺少可信集成提交，请核实原交付并受控接续。', 'No trusted integration commit. Verify the original delivery before resuming.'],
  ['请先处理待办或归档状态。', 'Check pending requests or the archive status first.'],
  ['已登记，请刷新查看进度。', 'Registered. Refresh to see progress.'],
]);

export function recoveryInstruction(value: string, locale: keyof typeof recoveryCopy) {
  if (locale === 'zh') return value;
  const instruction = instructions.get(value);
  if (instruction) return instruction;
  const count = /^(?:保留 (\d+) 个已通过任务和原提交。|保留 (\d+) 项已通过任务及原提交)$/.exec(value);
  if (count) {
    const passed = count[1] ?? count[2];
    return `Keep the original commits and ${passed} completed task${passed === '1' ? '' : 's'}.`;
  }
  return value
    .replace(/^(\S+) 验收未通过$/, '$1 failed acceptance')
    .replace(/^已报告累计 USD ([\d.e+-]+)$/, 'Reported total USD $1')
    .replace(/^在隔离副本复现、修复并定向验证，再回到 (.+) 验收。$/, 'Reproduce, repair and run targeted checks in an isolated copy, then recheck $1.')
    .replace(/^请为 (\S+) 确认计划内的定向测试命令。$/, 'Confirm the planned targeted test command for $1.')
    .replace(/^请为 (\S+) 单独授权 (\S+) (.+)。$/, 'Authorize $2 on $3 specifically for $1.');
}
