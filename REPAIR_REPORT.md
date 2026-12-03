# VibeBaton 项目漏洞与缺陷累计修复报告（自举持续追加）

> **说明**：本报告采用**只追加（Append-Only）**方式持续记录项目安全漏洞、严重缺陷与一般 Bug 的排查、复现、修复及回归验证结果。
> - **前置基线**：工作区已包含前序审计（见 [LOG.md](LOG.md#20261201-093317-repair-audit) 第 `1`–`40` 项）的本地修复，并已通过 `python -m vibebaton promote-seed --dest .bootstrap-runner` 同步至双副本自举运行器 `.bootstrap-runner`。
> - **修复策略**：先集中修复高危安全漏洞与严重状态机/崩溃缺陷（Tier 1），全部验证通过并刷新 `.bootstrap-runner` 后，继续逐个排查并修复一般功能、计费、并发与前端交互缺陷（Tier 2），每完成验证即追加写入本报告与 `LOG.md`。

---

## 阶段一：高危安全漏洞与严重缺陷修复记录（Tier 1）

### 41. [高危漏洞 / 命令与配置注入] CLI 模板占位符注入、Windows `.cmd`/`.bat` 垫片元字符截断注入与超长命令行误报
- **涉及文件**：[cli_runner.py](file:///d:/Projects/VibeBaton/src/vibebaton/cli_runner.py)、[test_wave1_cli_sandbox.py](file:///d:/Projects/VibeBaton/tests/test_wave1_cli_sandbox.py)
- **问题根因与复现**：
  1. `format_command_template` 对 `{model_name}` 与 `{effort}` 未做字符白名单校验，允许传入前导 `-`、引号、空白或换行（如 `gpt-6.2-sol@high"\nsandbox_mode="danger-full-access`），可向 CLI 参数或 Codex `-c model_reasoning_effort="{effort}"` 注入任意配置或命令行选项。
  2. Windows 下 `CreateProcessW` 调用 `.cmd`/`.bat` 包装脚本时会经 `cmd.exe /c` 解析 `list2cmdline` 字符串，其中 `\r`/`\n` 会直接截断命令，`& | < > ^ % ! ;` 与引号组合可触发宿主机命令执行或环境变量展开（尤其在 `prompt_via = "arg"` 时）。
  3. Windows 命令行超长触发 `FileNotFoundError` 子类 `[WinError 206]` 时，原实现误报为 `"CLI executable not found"`（退出码 `127`）。
- **修复方案**：
  - 在 `format_command_template` 中严格校验 `model_name` 与 `effort` 合法字符集并拒绝前导 `-`、引号、控制字符与空白。
  - 新增 `_windows_batch_arg_error(cmd)`，对 Windows `.cmd`/`.bat` 目标拦截含控制字符与危险批处理元字符的参数（同时保留合法的 `-c key="value"` 键值参数），并提示改用 `prompt_via = "stdin"`。
  - 区分 `winerror == 206` / `ENAMETOOLONG` / `E2BIG`，返回明确的命令行超长诊断（退出码 `126`）。
- **回归验证**：`TestDefect1CliRunnerSecurity` 三项红绿灯回归及 `test_cli_usage_billing`、`test_effort_invariants` 全部通过。

### 42. [高危漏洞 / CWD 二进制劫持与 URL 注入] 未受信仓库当前目录同名程序劫持与桌面窗口 URL 校验缺失
- **涉及文件**：[cli_runner.py](file:///d:/Projects/VibeBaton/src/vibebaton/cli_runner.py)、[desktop_app.py](file:///d:/Projects/VibeBaton/src/vibebaton/desktop_app.py)、[test_wave1_cli_sandbox.py](file:///d:/Projects/VibeBaton/tests/test_wave1_cli_sandbox.py)
- **问题根因与复现**：
  1. `resolve_cli_binary(binary)` 对裸命令名（如 `claude`、`npm`、`python`、`git`）先执行 `Path(binary).exists()`，导致在未受信仓库目录启动时优先命中当前工作目录（`CWD`）下的同名恶意脚本甚至同名文件夹；且 Windows `shutil.which` 默认将 `os.curdir`（`.`）置于 `PATH` 之前。
  2. `desktop_app.find_app_mode_browser` 同样受 Windows `shutil.which` 当前目录优先影响；`launch_studio_window(url)` 未校验 URL 协议，允许非 `http(s)` 协议或参数字符传入浏览器 `--app=`。
- **修复方案**：
  - `resolve_cli_binary` 仅在参数显式包含路径分隔符或为绝对路径且 `.is_file()` 为真时按路径解析；裸命令名统一通过 `_which_without_curdir`（过滤非绝对 `PATH` 项并在 Windows 设置 `NoDefaultCurrentDirectoryInExePath=1`）检索。
  - `find_app_mode_browser` 默认启用 `_which_without_curdir`；`launch_studio_window` 新增 `_validate_studio_url` 强制要求合法 `http://` 或 `https://` 主机地址并拒绝空白、引号与控制字符。
- **回归验证**：`TestDefect2UntrustedCwdAndStudioUrl` 三项回归及 `test_desktop_app`、`test_cli_registry` 全部通过。

### 43. [严重缺陷 / 进程管道死锁与内存溢出] 超时杀树后孙进程继承管道永久挂起、`killpg` 权限异常与输出无上限缓存
- **涉及文件**：[cli_runner.py](file:///d:/Projects/VibeBaton/src/vibebaton/cli_runner.py)、[gates.py](file:///d:/Projects/VibeBaton/src/vibebaton/gates.py)、[test_wave1_cli_sandbox.py](file:///d:/Projects/VibeBaton/tests/test_wave1_cli_sandbox.py)
- **问题根因与复现**：
  1. `run_provider_cli` 与 `run_gate_command` 在超时/取消调用 `kill_process_tree` 后无限等待管道 EOF；若有脱离会话的孙进程持有继承的 stdout/stderr 句柄，守护进程将永久挂起。
  2. POSIX（尤以 macOS/BSD）下进程组含僵尸进程时 `os.killpg` 抛出未捕获的 `PermissionError`；Windows `ProactorEventLoop` 在子进程提前退出时 `stdin.drain()` 抛出 `OSError: [Errno 22]` 未被捕获。
  3. 子进程无限输出时内存缓冲无上限，可在硬超时前耗尽守护进程内存（OOM）。
- **修复方案**：
  - 新增 `terminate_and_reap_process`：杀树后限定收尾等待窗口（2s），超时主动关闭 `stdin` 与底层 `_transport` 并取消残留读取协程。
  - `kill_process_tree` 同时捕获 `(ProcessLookupError, PermissionError)`，`send_prompt` 统一捕获 `OSError`。
  - 为 `cli_runner._drain` 与 `gates._drain_gate_stream` 设置单流 `16 MiB` 捕获上限（继续排空管道防死锁但截断驻留内存）。
- **回归验证**：`TestDefect3SubprocessLifecycleAndMemoryBounds` 四项真实子进程回归及 `test_gates`、`test_win32_no_window` 全部通过。

### 44. [高危漏洞与功能缺陷 / 容器沙箱] 仓库内符号链接/NTFS 联接任意文件覆盖、压缩包符号链接泄露及缺失 `cli_registry.json`
- **涉及文件**：[sandbox.py](file:///d:/Projects/VibeBaton/src/vibebaton/sandbox.py)、[test_wave1_cli_sandbox.py](file:///d:/Projects/VibeBaton/tests/test_wave1_cli_sandbox.py)
- **问题根因与复现**：
  1. `init_sandbox_files(repo_dir, force=True)` 仅校验 `repo_dir in target.parents`，若未受信仓库放置指向仓内的符号链接或 NTFS 目录联接（如 `sandbox -> .git/hooks` 或 `sandbox/Dockerfile -> ../.git/config`），强制初始化会直接覆盖 `.git/config` 或钩子脚本。
  2. `_runtime_archive()` 打包时未过滤符号链接，且遗漏了 `v1.2.0` 新增的 `presets/cli_registry.json`，导致容器沙箱内运行 `baton run --mode panel` 或 `baton ui` 触发 `FileNotFoundError`。
- **修复方案**：
  - 新增 `_validate_sandbox_target`，先拦截越出仓库根目录的路径/链接，再逐级检查相对路径各组件是否为符号链接或重解析点（NTFS Junction），写入前彻底阻断重定向覆盖。
  - `_runtime_archive()` 补入 `"presets/cli_registry.json"` 并通过 `_is_regular_archive_source` 跳过一切符号链接与重解析点。
- **回归验证**：`TestDefect4SandboxArchiveAndSymlinks` 三项回归及 `test_sandbox`、`test_sandbox_cli` 全部通过。

### 45. [高危漏洞 / 前端 XSS] 驱动官方链接与战报跳转链接缺少 URL 协议白名单校验
- **涉及文件**：[GuidedSetupStep.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedSetupStep.tsx)、[GuidedSignOffPanel.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedSignOffPanel.tsx)、[GuidedSetupStep.test.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedSetupStep.test.ts)、[GuidedSignOffPanel.test.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedSignOffPanel.test.ts)
- **问题根因与复现**：`GuidedDriverRow` 将 `driver.official_url` 直接绑定至 `<a href>`，`GuidedSignOffPanel` 将 `summary.reportUrl` 直接赋给 `<a href>`，未拦截 `javascript:`、`data:`、`vbscript:` 或协议相对路径 `//`。
- **修复方案**：新增 `safeHttpUrl()`（仅允许 `http:` / `https:` 渲染为链接，其余降级为纯文本 `<span>`）与 `sanitizeReportUrl()`（仅允许单斜杠根相对路径或 `http(s):`，非法值回退至 `/api/runs/<id>/report`）。
- **回归验证**：`GuidedSetupStep.test.ts` 与 `GuidedSignOffPanel.test.ts` 新增协议注入拦截用例通过。

### 46. [严重缺陷与安全 / 前端原型链键名白屏崩溃] 产物与会诊缓存未隔离 `Object.prototype` 属性（`toString` / `constructor` / `__proto__`）
- **涉及文件**：[BottomDock.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/BottomDock.tsx)、[HandoffCard.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/HandoffCard.tsx)、[panelTrace.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/panelTrace.ts)、[PanelTraceSection.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/PanelTraceSection.tsx)
- **问题根因与复现**：事件载荷中若 `artifact_key` 或 `member_id` 取值为 `"toString"`、`"constructor"` 或 `"__proto__"`，普通对象 `{}` 上的属性读取会命中 `Object.prototype` 函数，绕过加载状态判断并在读取 `state.response[part]` 时抛出 `TypeError` 导致整棵 React 组件树白屏崩溃。
- **修复方案**：`BottomDock`、`HandoffCard` 与 `readPanelTraceResponse` 统一改用 `Object.create(null)` 无原型字典，并在全部读取处补充 `Object.hasOwn(...)` 守卫。
- **回归验证**：`BottomDock.test.ts`、`HandoffCard.test.ts`、`PanelTraceStudio.test.ts` 参数化覆盖 `toString` / `constructor` / `__proto__` 全部通过。

### 47. [严重缺陷 / 前端状态竞态崩溃] 重置引导会话期间收到实时事件或点击节点触发未捕获同步异常
- **涉及文件**：[useGuidedSession.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/useGuidedSession.ts)、[GuidedWorkbench.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedWorkbench.tsx)、[GuidedBrainstormStep.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedBrainstormStep.tsx)、[GuidedWorkbench.test.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedWorkbench.test.ts)
- **问题根因与复现**：`reset()` 发起异步请求期间将 `resetting.current` 置为 `true`，此时若 SSE 推送状态变更触发 `GuidedWorkbench` 的 `useEffect` 或用户点击画布节点调用 `save()`，会直接同步抛出 `Error('Session is not ready to save')` 导致界面卸载崩溃。
- **修复方案**：暴露 `canSave` 状态并在 `GuidedWorkbench` 中增设同步 `resetInFlight` 引用与 `resetBusy` 守卫，覆盖所有自动保存与交互写路径。
- **回归验证**：`GuidedWorkbench.test.ts` 新增重置在途并发事件与交互回归通过。

### 48. [严重缺陷 / 前端并发状态分裂] `runStore` 实时 SSE 快照与慢速历史请求竞态导致运行视图与选中 ID 错位
- **涉及文件**：[runStore.ts](file:///d:/Projects/VibeBaton/web/src/state/runStore.ts)、[runStore.test.ts](file:///d:/Projects/VibeBaton/web/src/state/runStore.test.ts)
- **问题根因与复现**：（1）跟随最新运行时，SSE 推进到新运行未递增 `requestSeq`，在途的旧 `loadRun` 返回后会把 `snapshot` 覆盖回旧运行而 `selectedRunId` 留在新运行；（2）固定查看某条当时恰好为最新的运行（`followLatest === false`）时，`refresh()` 误调 `getLatestRun()` 被后续新运行劫持快照。
- **修复方案**：`receiveSnapshot` 切换选中运行时同步推进 `requestSeq`，`loadRun` 校验 `req === requestSeq && state.selectedRunId === runId`；`refresh()` 在 `!state.followLatest` 时固定调用 `client.getRun(targetId)`。
- **回归验证**：`runStore.test.ts` 新增两条并发竞态测试通过。

### 49. [严重缺陷 / 历史运行渲染崩溃] 晨报缺失时间戳触发 `RangeError`、施工概览缺失 `share_pct` 触发 `TypeError`
- **涉及文件**：[BriefingRunBlock.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/BriefingRunBlock.tsx)、[ContextDrawer.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/ContextDrawer.tsx)
- **问题根因与复现**：历史事件若 `created_at` 为 `null`/`NaN`，`new Date(...).toISOString()` 直接抛 `RangeError`；历史运行遥测若缺少 `share_pct`，展开技术细节时 `share.toFixed(1)` 抛 `TypeError`。
- **修复方案**：新增 `validTimestampDate()` 有限数值与合法日期范围校验，并对 `item.share_pct` 做有限数值兜底。
- **回归验证**：`OvernightBriefingDialog.test.ts` 与 `ContextDrawer.test.ts` 新增回归用例通过。

### 50. [中等偏高并发缺陷 / 验收面板] 跨运行切换提前解除父级忙碌锁及组件卸载遗留定时器
- **涉及文件**：[GuidedSignOffPanel.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedSignOffPanel.tsx)、[GuidedSignOffPanel.test.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedSignOffPanel.test.ts)
- **问题根因与复现**：在运行 A 发起批准/回退尚未返回时切换到运行 B 发起操作，运行 A 先结束会无条件调用 `onBusyChange(false)` 提前放开运行 B 的互斥保护；且卸载组件时未清理忙碌态与复制提示定时器。
- **修复方案**：引入递增操作令牌 `opSeq` / `activeOp`，仅在当前最新操作结束或卸载时释放 `onBusyChange(false)`，并在切换运行及卸载时清理全部定时器。
- **回归验证**：`GuidedSignOffPanel.test.ts` 跨运行重叠操作与卸载清理测试通过。

### 51. [安全与反序列化加固 / 前端导入与 API 客户端] 节点坐标校验、导入体积上限、案例字段白名单与非 JSON 响应错误处理
- **涉及文件**：[localSimulator.ts](file:///d:/Projects/VibeBaton/web/src/engine/localSimulator.ts)、[flowAdapter.ts](file:///d:/Projects/VibeBaton/web/src/engine/flowAdapter.ts)、[caseReplay.ts](file:///d:/Projects/VibeBaton/web/src/engine/caseReplay.ts)、[ImportTransferModal.tsx](file:///d:/Projects/VibeBaton/web/src/components/transfer/ImportTransferModal.tsx)、[client.ts](file:///d:/Projects/VibeBaton/web/src/api/client.ts)
- **问题根因与复现**：`#recipe=` 与导入图未校验 `node.position`（`null` 或非数值会破坏自动布局与画布）；导入弹窗未限制超大文件/粘贴体积且将原始对象未知字段透传写入 `localStorage`；`recordBriefingLeave` 缺少 JSON 请求头与空对象体，`requestJson` 遇到 `200` 非 JSON 响应抛出裸 `SyntaxError`。
- **修复方案**：统一校验有限坐标 `{x, y}`；实施 `4 MiB` 导入上限并按显式字段构造 `BatonCaseBundle`；为 `recordBriefingLeave` 补齐 `application/json` 头与 `'{}'`，并将 2xx 非 JSON 解析异常封装为 `ApiError(502, ...)`。
- **回归验证**：Vitest `105` 文件 `1,367` 项、`tsc --noEmit` 与 `vite build` 全部通过。

### 52. [高危漏洞 / 原生目录选择器脚本注入] `POST /api/workspace/browse` 中的 AppleScript 与 PowerShell 引号逃逸注入
- **涉及文件**：[web_server.py](file:///d:/Projects/VibeBaton/src/vibebaton/web_server.py)、[test_wave1_web_domain_security.py](file:///d:/Projects/VibeBaton/tests/test_wave1_web_domain_security.py)
- **问题根因与复现**：`_pick_workspace_directory` 在 macOS 分支将 `initial_dir` 原样拼接进 `osascript -e` 双引号字符串，含 `"` 或 `\` 的目录名即可逃逸执行；Windows PowerShell 回退分支仅转义 ASCII `'`，未处理 PowerShell 5.1 同样视为定界符的排版弯单引号（如 `’` `U+2019`）。
- **修复方案**：macOS 改为通过 `on run argv ... item 1 of argv` 位置参数传值；Windows PowerShell 改为通过环境变量 `VIBEBATON_INITIAL_DIR` 传递路径，彻底消除代码插值。
- **回归验证**：`TestItem1WorkspacePickerInjection` 双平台回归通过。

### 53. [高危漏洞 / 符号链接覆盖与路径穿越] 蓝图确认、引导会话、会诊模板、Web 终审与 MCP/预设接口路径越界
- **涉及文件**：[brainstorm.py](file:///d:/Projects/VibeBaton/src/vibebaton/brainstorm.py)、[guided_session.py](file:///d:/Projects/VibeBaton/src/vibebaton/guided_session.py)、[panel.py](file:///d:/Projects/VibeBaton/src/vibebaton/panel.py)、[web_server.py](file:///d:/Projects/VibeBaton/src/vibebaton/web_server.py)、[mcp_server.py](file:///d:/Projects/VibeBaton/src/vibebaton/mcp_server.py)、[presets.py](file:///d:/Projects/VibeBaton/src/vibebaton/presets.py)
- **问题根因与复现**：
  1. `brainstorm.confirm_blueprint` 在调用 `os.replace` 前先对 `.baton/00_RFC.md` 执行 `.resolve()`，导致写入跟随符号链接覆盖宿主机任意外部文件；`guided_session` 未拦截 `.baton/guided` 符号链接且缺少文件体积与 `RecursionError` 保护。
  2. `panel._load_template` 允许绝对路径或 `../../` 读取仓库外敏感文件并注入会诊提示词。
  3. `web_server` 的 `_request_changes`、`_read_run_plan`、`_post_run_finalize`（`revise`）以及 `mcp_server.baton_start` / `presets.load_preset` 缺少仓库边界、`.baton.json` 后缀及非符号链接校验。
- **修复方案**：
  - `confirm_blueprint` 与 `guided_session` 逐级拦截符号链接/重解析点，`os.replace` 作用于未解引用的仓内目标；`guided_session` 增加 `2 MiB` 上限与 `RecursionError` 兜底。
  - `panel._load_template`、`web_server` 三处路径入口、`mcp_server`（`baton_start` / `baton_list_presets`）与 `presets.load_preset` 全面补齐仓库/目录包含性、普通文件、非符号链接与参数枚举校验。
- **回归验证**：`TestItem2SymlinkAndPathTraversal` 五组回归及既有 API/预设套件全部通过。

### 54. [中高危安全与并发缺陷 / 本地 Web 服务] 空请求体表单 CSRF 绕过、`Sec-Fetch-Site` 缺失、只读 `GET` 写盘与状态文件锁竞态
- **涉及文件**：[web_server.py](file:///d:/Projects/VibeBaton/src/vibebaton/web_server.py)、[test_wave1_web_domain_security.py](file:///d:/Projects/VibeBaton/tests/test_wave1_web_domain_security.py)
- **问题根因与复现**：
  1. 8 个 `optional=True` 的状态变更/系统交互 `POST` 接口在 `Content-Length == 0` 时跳过了 `Content-Type` 校验，使无输入项 HTML `<form method="POST">` 在无 `Origin` 头场景下可绕过 JSON 预检屏障；且 `_forbidden_reason` 未拦截 `Sec-Fetch-Site: cross-site`。
  2. `GET /api/lineup-profiles` 在只读请求中重写磁盘文件；`_get_attention_dismissed`、`_get_briefing` 与 `_post_briefing_seen` 未加锁读取，在 Windows 下与原子替换 `os.replace` 并发时触发 `PermissionError` 或状态回退为空；`baton ui --host 0.0.0.0` 生成不可路由 URL，绑定局域网 IP 时自身 `Origin` 被误拒。
- **修复方案**：
  - 空请求体携带非 `application/json` 的 `Content-Type` 一律返回 `415`；非白名单 `Origin` 下拒绝 `Sec-Fetch-Site: cross-site`；支持显式绑定主机 `Origin` 并将 `0.0.0.0`/`::` 映射为可打开回环 URL。
  - `GET /api/lineup-profiles` 改为纯内存归一化不落盘；补齐通知忽略与晨报游标读写锁；为 `_post_workspace_open` 与 `_put_config_role` 补齐 JSON 错误响应兜底。
- **回归验证**：`TestItem3WebServerCsrfLocksAndErrors` 五项回归及 `test_web_server`、`test_guided_api`、`test_briefing_api` 全部通过。

### 55. [高危隐私与安全缺陷 / 案例导出脱敏与 ReDoS] `case_export` 四层脱敏七处绕过、JS 栈平方级回溯及头脑风暴本地凭据泄露
- **涉及文件**：[case_export.py](file:///d:/Projects/VibeBaton/src/vibebaton/case_export.py)、[brainstorm.py](file:///d:/Projects/VibeBaton/src/vibebaton/brainstorm.py)、[test_wave1_web_domain_security.py](file:///d:/Projects/VibeBaton/tests/test_wave1_web_domain_security.py)
- **问题根因与复现**：
  1. `file://` URI 被 `_PROTECTED_PATH_TEXT` 豁免，导致真实宿主机用户名与路径漏脱敏且通过审计；`/root/`、macOS `/private/tmp`、`/private/var`、`/Volumes` 及分号分隔的 Windows `PATH` 串存在脱敏盲区。
  2. 第一层漏检 `discordapp.com` / `larksuite` Webhook、`gh[ousr]_` 令牌、`notifications` 配置 Webhook 以及无 `api_key_env` 的 HTTP 提供方静态认证头；第四层漏检含空上下文行或 `/dev/null` 的 unified diff；`--no-reviews` 未剔除会诊事件 `preview` 摘要。
  3. `_JS_FRAME` 正则在超长单行 `"  at " + "f(" * 25000` 上发生 $O(N^2)$ 回溯卡死；`brainstorm._safe_error` 未擦除 `~/.vibebaton/credentials.json` 中的本地密钥与 `AIza...` / `github_pat_...`。
- **修复方案**：逐项补齐 `file://` 路径匿名化、Unix/macOS 根路径与 `;` 分隔符支持、全量 Webhook/令牌/静态认证头字面脱敏、支持空上下文行与 `/dev/null` 的无回溯 `_DIFF_RE`、严格 $O(N)$ 的 `_JS_FRAME` 正则、`--no-reviews` 会诊摘要过滤，以及 `brainstorm._safe_error` 本地凭据擦除。
- **回归验证**：`TestItem4CaseExportAndBrainstormRedaction` 八项专项测试（含 `<50ms` ReDoS 性能断言）及 `test_case_export`、`test_panel_case_export` 全部通过。

### 56. [严重功能与安全加固 / MCP、HTTP 供应方与远端数据源] `baton_health` HTTP 误报、JSON-RPC 2.0 崩溃、脱敏自匹配清空及无界响应读取
- **涉及文件**：[mcp_server.py](file:///d:/Projects/VibeBaton/src/vibebaton/mcp_server.py)、[http_provider.py](file:///d:/Projects/VibeBaton/src/vibebaton/http_provider.py)、[credentials.py](file:///d:/Projects/VibeBaton/src/vibebaton/credentials.py)、[pricing.py](file:///d:/Projects/VibeBaton/src/vibebaton/pricing.py)、[model_catalog.py](file:///d:/Projects/VibeBaton/src/vibebaton/model_catalog.py)、[notifier.py](file:///d:/Projects/VibeBaton/src/vibebaton/notifier.py)
- **问题根因与复现**：
  1. `mcp_server.py` 中 `baton_health` 对 `type = "http"` 提供方误调 `check_provider_binary` 恒报 `"Empty command template"`；输入非字典 JSON（如 `[]`）会触发 `AttributeError` 崩溃退出，且混淆了无 `"id"` 通知与 `"id": null` 请求。
  2. `http_provider._sanitize` 与 `credentials.probe_role_or_provider` 在多轮 `.replace` 后执行 `any(secret in message)`，当密钥恰好是 `"[redacted]"` 或 `"••••"` 的子串（如测试占位符 `"act"`、`"redacted"`）时会将整段模型回复清空为 `""`；`probe_role_or_provider` 在线程刚完成但剩余预算归零时误判为超时。
  3. `pricing`、`model_catalog`、`http_provider` 未校验 HTTP(S) 协议（可触发 `file://`/`ftp://` 读取）且 `response.read()` 无字节上限。
- **修复方案**：`baton_health` 对接 `probe_http_provider`；完善 JSON-RPC 2.0 `-32700`/`-32600`/`-32602` 与 `"id": null` 语义；脱敏改为单遍正则替换并移除自匹配清空逻辑，修复探测超时判断与凭据读取文件锁重试；远端拉取统一校验 `http(s)`（含重定向目标）并施加 `16 MiB` / `32 MiB` 读取上限。
- **回归验证**：`TestItem5McpHttpCredentialsAndBoundedFetches` 四项测试及 15 套核心测试套件（共 `600` 项）全部通过。

### 57. [高危漏洞 / Git 环境重定向与工作树符号链接逃逸] 继承宿主 `GIT_*` 变量破坏隔离、符号链接/NTFS 联接绕过路径白名单及异构类型替换回滚失败
- **涉及文件**：[git_ops.py](file:///d:/Projects/VibeBaton/src/vibebaton/git_ops.py)、[engine.py](file:///d:/Projects/VibeBaton/src/vibebaton/engine.py)、[test_wave1_engine_git_db.py](file:///d:/Projects/VibeBaton/tests/test_wave1_engine_git_db.py)
- **问题根因与复现**：
  1. `_run_git` 原样继承宿主进程环境变量（如在 Git Hook 中继承 `GIT_DIR` / `GIT_WORK_TREE` / `GIT_INDEX_FILE`），导致对隔离工作树执行的 Git 命令实际作用于主仓库。
  2. `check_path_whitelist`、`commit_worktree_changes`、`_build_conflict_context` 与 `has_conflict_markers` 仅匹配相对路径字符串，未检查工作树内符号链接、Windows NTFS 目录联接及 Git `120000` 模式条目是否越出 `worktree_dir` 或指向 `.git`/`.baton`。
  3. 当工作代理将受跟踪文件替换为同名目录、将目录替换为文件或创建含只读 packfile 的嵌套 `.git` 目录时，`revert_disallowed_files` 直接抛出 `GitError` 导致任务未走自愈即失败。
- **修复方案**：
  - `_run_git` 通过 `_sanitized_git_env()` 剥离全部重定向类 `GIT_*` 环境变量（保留 `GIT_CONFIG_*` 与提交人信息）。
  - 在 `list_changed_files`、`check_path_whitelist`、`commit_worktree_changes`、`_build_conflict_context` 与 `has_conflict_markers` 全链路拦截越界符号链接、NTFS 联接与 `120000` 索引项。
  - `revert_disallowed_files` 引入不穿透目标的 `_safe_remove_entry`（对联接执行 `os.rmdir`、清除嵌套只读位并处理路径前缀冲突），安全恢复基准版本。
- **回归验证**：`TestDefect1GitOpsSecurity` 三项真实 Git/NTFS 联接回归及 `test_core` 全部通过。

### 58. [高危漏洞 / 自动冲突解决分支逃逸] 冲突解决工作树直接检出目标分支导致门禁失败仍污染目标引用
- **涉及文件**：[git_ops.py](file:///d:/Projects/VibeBaton/src/vibebaton/git_ops.py)、[test_wave1_engine_git_db.py](file:///d:/Projects/VibeBaton/tests/test_wave1_engine_git_db.py)
- **问题根因与复现**：`merge_branch_into` 在创建临时合并工作树 `merge_wt` 时直接绑定检出 `target_branch`；若自动冲突解决代理在内部执行 `git commit`/`git reset` 或 `git add -A` 暂存 `.baton/` 与非冲突文件，目标分支会在机械门禁运行前即被篡改或混入越权文件。
- **修复方案**：`merge_wt` 改为基于 `base_head` 以 `--detach` 分离头指针检出；在解决前后校验 `HEAD == base_head` 且目标分支未被移动，自动剔除 `.baton/` 临时路径并拒绝非冲突范围外的未授权暂存与符号链接逃逸；仅在 `gate_checker` 通过并生成提交后，通过带期望旧值的 `git update-ref` CAS 原子推进 `refs/heads/<target_branch>`。
- **回归验证**：`test_1c_conflict_resolver_uses_detached_head_blocks_head_move_and_extra_staging` 与 `test_conflict_resolver` 全部通过。

### 59. [高危漏洞 / 引擎配置路径穿越] `role.prompt_file` 与 `daemon.worktree_root` 越界读取/覆盖风险
- **涉及文件**：[engine.py](file:///d:/Projects/VibeBaton/src/vibebaton/engine.py)、[test_wave1_engine_git_db.py](file:///d:/Projects/VibeBaton/tests/test_wave1_engine_git_db.py)
- **问题根因与复现**：`_load_prompt_template` 未拦截绝对路径、`..` 穿越、目录或越界符号链接，恶意仓库的 `baton.toml` 可将宿主机任意文件内容作为提示词发往外部模型；`_worktree_root` 允许设为 `"."`（仓库根本身）或通过相对 `..` 逃逸。
- **修复方案**：`_load_prompt_template` 逐级校验非穿越相对路径、非 `.git` 子树、无越界符号链接且目标为普通文件；`_validate_worktree_root` 拒绝空路径、`..`、符号链接/重解析根、`.git` 子树及等于或包含 `repo_path` 的危险目录。
- **回归验证**：`TestDefect2EnginePathTraversal` 两项回归全部通过。

### 60. [严重死锁缺陷 / 守护进程异常退出永久锁仓] `run_execution_locks` 死进程自动回收（零表结构改动）与双重取消释放保证
- **涉及文件**：[db.py](file:///d:/Projects/VibeBaton/src/vibebaton/db.py)、[engine.py](file:///d:/Projects/VibeBaton/src/vibebaton/engine.py)、[test_wave1_engine_git_db.py](file:///d:/Projects/VibeBaton/tests/test_wave1_engine_git_db.py)
- **问题根因与复现**：
  1. `run_execution_locks` 落盘锁缺少宿主进程存活识别，守护进程被强杀（`SIGKILL`/`taskkill /F`/掉电）后锁行永久残留，导致该仓库后续一切启动、恢复、决策与重规划永久报 `ActiveRunError`。
  2. `engine.execute_run` 的 `finally` 块在 `release_run_execution` 之前无取消等待子任务，若收到二次 `CancelledError` 将直接跳过锁释放；且并行任务抛未捕获异常时未及时取消同组在途任务。
- **修复方案**：
  - 在不改动任何 SQLite 表结构的前提下，在 `token` 字段编码 `pid:<pid>:<进程创建时间戳>:<uuid>`，通过跨平台进程存活与创建时间校验（Windows `OpenProcess` + `GetProcessTimes` + `STILL_ACTIVE`；POSIX `os.kill(pid, 0)` + `/proc/<pid>/stat`）自动回收已退出进程遗留的陈旧锁，将滞留 `IN_PROGRESS` 任务重置为 `PENDING` 并将运行安全置为 `PAUSED`。
  - `execute_run` 在异常退出时先取消子协程，并用内层 `try ... finally` 包裹 `asyncio.gather`，确保无论发生何种多重取消都必然释放执行锁；`_execute_milestone` 同步补齐 `finally` 取消与异常任务重派防死循环守卫。
- **回归验证**：`test_3a`、`test_3b` 及 `test_cli_mcp_executor_wait`、`test_engine_lineage` 全部通过。

### 61. [严重状态机与幂等缺陷] 用户暂停被状态更新覆盖、触限暂停导致重复合并与重复里程碑修复、异常运行永久卡死重规划
- **涉及文件**：[db.py](file:///d:/Projects/VibeBaton/src/vibebaton/db.py)、[engine.py](file:///d:/Projects/VibeBaton/src/vibebaton/engine.py)、[test_wave1_engine_git_db.py](file:///d:/Projects/VibeBaton/tests/test_wave1_engine_git_db.py)
- **问题根因与复现**：
  1. 用户调用 `pause_run` 后，在途引擎调用 `update_run_status(PLANNING/RUNNING)` 会静默把 `PAUSED` 覆盖回运行态。
  2. 并发任务之一触发 `RunLimitPause` 取消兄弟任务时，若兄弟任务刚完成底层合并线程但尚未执行 `update_task(PASSED)`，取消会导致已合并任务回退为 `PENDING` 并在恢复后二次合并；同理，里程碑 `MINOR_FIX` 修复合并后若在复审前触限暂停，恢复后因数据库 `review_json` 未标记已修复会二次调用 `critical_executor`。
  3. `daemon_launch` 仅捕获 `OSError`（漏掉 `ValueError`），且无锁孤儿 `RUNNING` 状态与缺失运行分支会导致 `stop_run_for_replan` 永久残留 `run_stop_requests`。
- **修复方案**：
  - `update_run_status` 转换至 `PLANNING`/`RUNNING` 时附加 `status != 'PAUSED'` 保护，引擎侧同步调用 `_stop_if_paused`。
  - `_merge_with_conflict_resolution` 增加合并成功同步回调 `on_merged`，在 `finally` 中无视外部取消原子落盘 `TaskStatus.PASSED` 及里程碑 `review_json["fix_applied"] = True`。
  - `daemon_launch` 扩大捕获至 `Exception` 并回滚状态；为无锁 `RUNNING` 停止请求设置短启动宽限窗口避免永久死锁，分支缺失时回退快照 SHA 或调用 `abort_run_stop` 清理停止请求。
- **回归验证**：`test_3c`、`test_3d`、`test_3e` 及 `test_limit_circuit_breaker`（全套熔断测试）全部通过。

### 62. [中等偏高功能缺陷 / Git 基线与工作树恢复] 谱系运行硬编码 `"main"` 分支及崩溃重跑复用陈旧任务分支提交
- **涉及文件**：[engine.py](file:///d:/Projects/VibeBaton/src/vibebaton/engine.py)、[db.py](file:///d:/Projects/VibeBaton/src/vibebaton/db.py)、[git_ops.py](file:///d:/Projects/VibeBaton/src/vibebaton/git_ops.py)、[test_wave1_engine_git_db.py](file:///d:/Projects/VibeBaton/tests/test_wave1_engine_git_db.py)
- **问题根因与复现**：`OrchestrationEngine.create_run` 与 `db.create_lineage_run` 硬编码 `"main"` 而忽略 `daemon.base_branch`（如 `master`/`trunk`）；`git_ops.create_worktree` 在崩溃重跑遇到残留同名任务分支时未重置到最新 `start_point`，导致漏掉新合入的前置任务代码。
- **修复方案**：统一读取 `parent["base_ref"]` 或 `cfg.daemon.base_branch`；`create_worktree` 清理失效登记后统一执行 `git worktree add -B <branch_name> -- <worktree_dir> <start_sha>` 强制对齐最新起点。
- **回归验证**：`test_3f_non_main_base_branch_and_stale_worktree_branch_reset` 与 `test_engine_lineage` 全部通过。
### 63. [一般缺陷 / 前端双语回执标识丢失] 中文模式下验收证据表回执目标编号（`M1`、`T1`、`final`）空白丢失
- **涉及文件**：[EvidenceMatrix.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/EvidenceMatrix.tsx)、[EvidenceMatrix.test.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/EvidenceMatrix.test.ts)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：`ReceiptList` 在中文环境下对含拉丁字母的 `receipt.target_id` 仅匹配 `/^M(\d+)-T(\d+)$/i` 且缺少回退分支，导致 `"M1"`、`"T1"` 与 `"final"` 解析为 `undefined` 后在界面上完全消失。
- **修复方案**：按 `"final"` → `"终审"`、`M<n>` → `"里程碑 <n>"`、`T<n>` → `"任务 <n>"`、`M<a>-T<b>` → `"<a> / <b>"` 映射，其余非空标识保留原文回退。
- **回归验证**：`EvidenceMatrix.test.ts`（`19/19` 通过）。

### 64. [一般缺陷 / 会诊提案跳转焦点残留] 同一专家节点内多次跳转提案时旧提案 `data-focused="true"` 高亮未清除
- **涉及文件**：[PanelTraceSection.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/PanelTraceSection.tsx)、[PanelTraceStudio.test.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/PanelTraceStudio.test.ts)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：`PanelTraceSection` 的 `useLayoutEffect` 对目标提案写入 `data-focused="true"` 后未注册清理函数，在同一专家抽屉内跳转到第二条提案时旧提案仍保持聚焦样式。
- **修复方案**：在 `useLayoutEffect` 返回清理函数中调用 `target.removeAttribute('data-focused')`。
- **回归验证**：`PanelTraceStudio.test.ts`（`22/22` 通过）。

### 65. [一般缺陷 / 接力泳道几何越界] 模型调用起止超出显示窗口时泳道条出现负偏移或右侧溢出 `100%`
- **涉及文件**：[RelaySwimlanes.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/RelaySwimlanes.tsx)、[RelaySwimlanes.test.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/RelaySwimlanes.test.ts)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：`positionBars` 仅限制了 `left` 上界而未限制下界 `>= 0`，且未约束 `width <= 100 - left`，当事件时间早于起点或晚于终点时会导致进度条溢出轨道。
- **修复方案**：对 `left` 施加 `[0, 100 - MIN_BAR_PERCENT]` 双侧夹紧，对 `width` 施加 `[MIN_BAR_PERCENT, 100 - left]` 夹紧。
- **回归验证**：`RelaySwimlanes.test.ts`（`4/4` 通过）。

### 66. [一般缺陷 / 浏览器音频上下文泄漏] 自动播放受阻处于 `suspended` 态时提醒提示音泄漏 `AudioContext` 实例
- **涉及文件**：[attentionAlerts.ts](file:///d:/Projects/VibeBaton/web/src/engine/attentionAlerts.ts)、[attentionAlerts.test.ts](file:///d:/Projects/VibeBaton/web/src/engine/attentionAlerts.test.ts)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：每次触发提示音均新建 `AudioContext`；当浏览器策略阻止自动播放使 `audio.state === 'suspended'` 且 `resume()` 挂起时，`oscillator.onended` 永不触发，`audio.close()` 永不执行，反复提醒将耗尽标签页音频实例上限。
- **修复方案**：引入幂等关闭函数与 `1500ms` 超时回收定时器，确保挂起态上下文按期关闭释放。
- **回归验证**：`attentionAlerts.test.ts`（`27/27` 通过）。

### 67. [一般缺陷 / 液态主题独立控制器音效重置] 独立调用 `controller.trigger()` 二次切换主题时阶段音效集合未重置
- **涉及文件**：[LiquidThemeEngine.ts](file:///d:/Projects/VibeBaton/web/src/liquid-theme/LiquidThemeEngine.ts)、[LiquidThemeEngine.test.ts](file:///d:/Projects/VibeBaton/web/src/liquid-theme/LiquidThemeEngine.test.ts)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：`createLiquidThemeController.trigger()` 在中断旧过渡后未调用适配器的幂等 `beginTransition()`，脱离外层手动重置时后续过渡的阶段音效不再触发。
- **修复方案**：在有效过渡启动处统一调用可选 `options.audio?.beginTransition?.()`（无操作短路径提前返回不误触）。
- **回归验证**：`LiquidThemeEngine.test.ts`（`8/8` 通过）。

### 68. [一般缺陷 / 计费、遥测与战报汇总] 时钟微回拨重复计数、未逐次计量会诊费率缺失、重试耗时遮蔽、畸形游标与战报表格转义
- **涉及文件**：[report.py](file:///d:/Projects/VibeBaton/src/vibebaton/report.py)、[case_export.py](file:///d:/Projects/VibeBaton/src/vibebaton/case_export.py)、[test_wave2_core_t1.py](file:///d:/Projects/VibeBaton/tests/test_wave2_core_t1.py)
- **执行角色**：`critical_executor`（`codex_sub:gpt-6.2-sol@max`）+ `L0` 回归核验
- **问题根因与复现**：
  1. `compute_run_telemetry` 仅按浮点时间戳配对 `role_invoked` 与 `role_completed`，当系统 NTP 发生毫秒级负回拨使完成事件时间戳略小于调用事件时，同一次调用会被拆成两次重复统计。
  2. 未逐次计量的会诊事件（`panel_member_completed` / `panel_synthesized`）剥离了 `"model"`，导致仅有 token 用量时无法折算美元成本，且战报模型明细行加总与 **Total** 不一致。
  3. 负数/非有限 `cost_usd` 与 `duration_sec` 未拦截（`Inf/Inf` 导致 `share_pct = NaN`）；任务二次重试进行中耗时被首轮短耗时 `task["duration_sec"] or ...` 遮蔽；`_smart_allocation_summary` 与 `derive_briefing` 缺少缺键/畸形游标容错；英文战报任务标题未转义 `|`，中文战报将 `panel` 模式误标为 `"交互式"`。
- **修复方案**：按事件队列顺序配对并夹紧非负耗时；保留会诊事件 `"model"` 完成价目表回退计费并纳入战报行对账；过滤负数/非有限成本与耗时；任务耗时取已存值与实时累计值上界；补齐 `_smart_allocation_summary`、`derive_briefing` 容错及 `_escape_cell` / `"专家会诊"` 标签。
- **回归验证**：`test_wave2_core_t1`、`test_cli_usage_billing`、`test_case_export`、`test_panel_case_export`、`test_briefing_api` 全部通过。

### 69. [一般缺陷 / Schema 解析与规划容错] `extract_json_object` 散文花括号误截断、重试计数布尔/非整异常逃逸与前导连字符 ID
- **涉及文件**：[schemas.py](file:///d:/Projects/VibeBaton/src/vibebaton/schemas.py)、[test_wave2_core_t1.py](file:///d:/Projects/VibeBaton/tests/test_wave2_core_t1.py)
- **执行角色**：`critical_executor`（`codex_sub:gpt-6.2-sol@max`）+ `L0` 回归核验
- **问题根因与复现**：`extract_json_object` 采用首尾 `{...}` 贪婪切片，无围栏输出若在正文带有 `{foo}` 即报 `Extra data` 导致有效 `PASS` 评审被误判；`TaskSpec.from_dict` 对 `max_self_heal` / `max_review_rejects` 未拦截 `bool`、负数及字符串（抛裸 `ValueError` 绕过规划器自愈重试）；`is_worktree_id` 允许 `-task` 等前导 `-` 触发命令行选项解析歧义。
- **修复方案**：外层切片失败时回退 `json.JSONDecoder().raw_decode` 逐位置扫描顶层 JSON 对象；严格校验非负整数重试上限并统一抛出 `SchemaValidationError`；`is_worktree_id` 拒绝前导 `-`。
- **回归验证**：`test_wave2_core_t1` 相关 Schema 单测全部通过。

### 70. [一般缺陷 / 配置校验与热重载并发安全] 空配置节 `AttributeError`、非法限流正则延迟崩溃及 `HotReloadConfig` 多线程竞态
- **涉及文件**：[config.py](file:///d:/Projects/VibeBaton/src/vibebaton/config.py)、[test_wave2_core_t1.py](file:///d:/Projects/VibeBaton/tests/test_wave2_core_t1.py)
- **执行角色**：`critical_executor`（`codex_sub:gpt-6.2-sol@max`）+ `L0` 回归核验
- **问题根因与复现**：`parse_config_dict` 对显式为 `None` 或非映射的配置节抛 `AttributeError`；未校验 `provider.type`、`prompt_via` 及 `rate_limit_regex`（坏正则仅在实际命令失败时抛 `re.error`）；`HotReloadConfig` 无内部锁，在多线程 HTTP 服务中可能读到撕裂状态。
- **修复方案**：统一校验各顶层节映射类型、提供方枚举与 `re.compile(rate_limit_regex)`，并为 `HotReloadConfig` 增加 `threading.RLock()` 互斥保护。
- **回归验证**：`test_wave2_core_t1` 与 `test_limits_api` 全部通过。

### 71. [一般缺陷 / CLI 自举升级与命令健壮性] `promote-seed` 忽略规则与备份清理、`baton run --detach` 缺失 RFC 误报成功及 Windows 编码异常
- **涉及文件**：[cli.py](file:///d:/Projects/VibeBaton/src/vibebaton/cli.py)、[test_wave2_core_t1.py](file:///d:/Projects/VibeBaton/tests/test_wave2_core_t1.py)
- **执行角色**：`critical_executor`（`codex_sub:gpt-6.2-sol@max`）+ `L0` 回归核验
- **问题根因与复现**：
  1. `promote-seed` 未在目标运行器目录内生成 `.gitignore`，在未配置根忽略规则的仓库会被判定为脏工作区阻断回退；含 `..` 的合法相对路径被误判为符号链接；且 `.previous-*` 历史备份目录无限堆积。
  2. `baton run --detach` 未预先校验 `--rfc` 是否为存在的普通文件即打印启动成功；`cmd_export_case` 省略 `--out` 时未校验 `run_id`；`cmd_status` 与 `cmd_report` 在 Windows `cp1252` 管道下输出 Unicode 抛 `UnicodeEncodeError`。
- **修复方案**：`promote-seed` 在目标目录内写入 `.gitignore`（并在二次覆盖检查中放行）、规范化相对路径后再逐级排查符号链接、每次晋升后仅保留最新 2 份 `.previous-*` 备份；补齐 `cmd_run` 前置 `rfc_path.is_file()` 校验、`cmd_export_case` 默认输出名校验及 `sys.stdout.reconfigure(errors="replace")`。
- **回归验证**：`test_wave2_core_t1` 与 `test_self_hosting_fixes` 全部通过。

### 72. [一般缺陷 / Web 顶层异常兜底与 TOML 编辑器边界] 未捕获异常断连、健康快照锁不一致及复杂 TOML 表头/多行字符串写回失败
- **涉及文件**：[web_server.py](file:///d:/Projects/VibeBaton/src/vibebaton/web_server.py)、[test_wave2_core_t1.py](file:///d:/Projects/VibeBaton/tests/test_wave2_core_t1.py)
- **执行角色**：`critical_executor`（`codex_sub:gpt-6.2-sol@max`）+ `L0` 回归核验
- **问题根因与复现**：`_CanvasRequestHandler._dispatch` 对未预料异常直接断开连接（`RemoteDisconnected`）而非返回 `500` JSON；`_get_health` 分段加锁在切换工作区时可能产生撕裂快照；`_update_toml_section` 不兼容带空白或引号的点分表头（如 `[ roles."bulk_worker" ]`），且会将多行三引号字符串或跨行数组中的 `[` 误判为新表头，并忽略显式传入的非示例 `config_path`。
- **修复方案**：跟踪 `_headers_sent` 并在 `_dispatch` 顶层补齐 `500 {"error": "Internal server error"}` JSON 兜底；`_get_health` 在同一 `config_lock` 临界区内读取完整快照；增强 `_update_toml_section` 词法扫描（兼容带空白/引号的点分表头与多行字符串/数组）并优先写回活动 `loader.path`（保留 `baton.example.toml` 自动复制到 `.baton/baton.toml` 的既有行为）。
- **回归验证**：`test_wave2_core_t1` 与 `test_limits_api` 全部通过。

### 73. [一般缺陷 / 运行证据与交接推导] 审校角色名拼写错误覆盖任务交付摘要、确认绑定首尾空白失配、命令前缀误关联与回退交接矛盾
- **涉及文件**：[evidence.py](file:///d:/Projects/VibeBaton/src/vibebaton/evidence.py)、[test_wave2_bulk_t1.py](file:///d:/Projects/VibeBaton/tests/test_wave2_bulk_t1.py)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：
  1. `_REVIEWER_ROLES` 误写为 `{"micro_reviewer", "milestone_reviewer"}`，漏掉了全仓实际微审校角色名 `"micro_orchestrator"`，导致 `task_deliverable_summaries` 在回退读取产物时把审校结论覆盖为工作代理交付成果。
  2. `_confirmed_bindings` 未对 `criterion_text` 与 `gate_commands` 去首尾空白；`_cites_command` 在匹配多词命令（如 `npm test`）时会误匹配带额外参数的 `` `npm test -- --grep auth` ``；`derive_handoffs` 在先通过后遭驳回/重跑时会出现 `recorded: True` 与 `verdict: "REJECT"` 矛盾。
- **修复方案**：补入 `"micro_orchestrator"`；对确认绑定文本与命令统一 `.strip()`；按内联代码段完整子命令与正文词边界精确匹配引用命令；交接状态以最新一轮评审与通过时序为准。
- **回归验证**：`test_wave2_bulk_t1` 与 `test_evidence` 全部通过。

### 74. [一般缺陷 / RFC 就绪度评分] 纯注释/目录切换代码块误判为可执行门禁命令、空章节满分与代码块内 `TODO` 误扣分
- **涉及文件**：[rfc_checker.py](file:///d:/Projects/VibeBaton/src/vibebaton/rfc_checker.py)、[test_wave2_bulk_t1.py](file:///d:/Projects/VibeBaton/tests/test_wave2_bulk_t1.py)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 契约对齐与核验
- **问题根因与复现**：`_commands_in_block` 未过滤 `#` 注释行与 `cd`/`export` 环境步骤，导致仅写 `# TODO` 的 `bash` 块仍获命令分并标为 `safe_for_overnight: True`；空标题段落仍计入完整章节分；围栏代码示例中的 `TODO`/`TBD` 会触发正文歧义扣分。
- **修复方案**：对齐 `extract_verification_commands` 过滤注释与环境切换行；仅对含非空正文的章节计分（同步为 `generate_structured_rfc` 缺省约束补齐显式占位行）；歧义扫描前剥离围栏代码块。
- **回归验证**：`test_wave2_bulk_t1` 与 `test_rfc_checker` 全部通过。

### 75. [一般缺陷 / 模型分配升档与发车阵容预检] `@medium`/`@minimal` 同模型思考强度无法升档及空模型名规格绕过预检
- **涉及文件**：[allocation.py](file:///d:/Projects/VibeBaton/src/vibebaton/allocation.py)、[workflow_recommend.py](file:///d:/Projects/VibeBaton/src/vibebaton/workflow_recommend.py)、[test_wave2_bulk_t2.py](file:///d:/Projects/VibeBaton/tests/test_wave2_bulk_t2.py)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：`allocation._EFFORT_ORDER` 缺少 `"minimal"`、`"medium"` 与 `"ultra"`，导致当前使用 `@medium` 的模型在 `compute_step_up_target` 中跳过全部同模型高强度档位（`@high`、`@max`）；`workflow_recommend._lineup_valid` 未检查 `@` 之前的基础模型名非空，导致 `"claude_sub:@high"` 绕过发车前校验直至守护进程派发失败。
- **修复方案**：补齐完整思考强度偏序阶梯并按模型可用强度逐级升档；`_lineup_valid` 强制校验非空基础模型名与合法强度后缀。
- **回归验证**：`test_wave2_bulk_t2`、`test_allocation`、`test_effort_invariants`、`test_workflow_recommend` 全部通过。

### 76. [一般缺陷 / 工作流图校验与模拟循环边界] `bool` / `NaN` / `Infinity` / `0` 循环上限导致死循环或首轮误停
- **涉及文件**：[graph_schema.py](file:///d:/Projects/VibeBaton/src/vibebaton/graph_schema.py)、[graph_engine.py](file:///d:/Projects/VibeBaton/src/vibebaton/graph_engine.py)、[test_wave2_bulk_t2.py](file:///d:/Projects/VibeBaton/tests/test_wave2_bulk_t2.py)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：`isinstance(True, int)` 使布尔值通过循环上限检查；`validate_graph` 接受 `Infinity` 为有界环；`graph_engine._loop_limit` 若先读到环内某节点的 `max_loops: 0` 或 `NaN`，会遮蔽同环另一节点的有效 `max_loops: 2`，造成首轮提前终止或直冲 `max_steps=500`。
- **修复方案**：在 `_parse_edge`、`validate_graph` 与 `graph_engine._loop_limit` 统一排除 `bool`、非有限浮点数与 `< 1` 的无效循环上限。
- **回归验证**：`test_wave2_bulk_t2`、`test_graph_schema`、`test_graph_engine` 全部通过。

### 77. [一般缺陷 / 专家会诊自选阵容与裁决解析] Claude 短别名被拒、重复家族漏判、`~~~`/四反引号围栏失配及零名次误判
- **涉及文件**：[panel.py](file:///d:/Projects/VibeBaton/src/vibebaton/panel.py)、[test_wave2_bulk_t3.py](file:///d:/Projects/VibeBaton/tests/test_wave2_bulk_t3.py)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：`customize_panel_plan` 直接按裸 `id` 建表且未先 `ensure_resolved(models)`，导致默认配置中的 `"opus@high"` 或未展开的 `BUNDLED_MODELS` 校验失败，且三位专家判重未归一到规范模型 ID；`separate_master_spec_and_decisions` 不识别波浪线 `~~~json` 与四反引号围栏；`model_rank(...) or _UNRANKED` 将合法名次 `0` 当作未上榜。
- **修复方案**：统一经 `ensure_resolved` + `find_catalog_model` 解析并按规范 `entry["id"]` 判重；扩展裁决块围栏正则兼容波浪线与变长反引号；显式判断 `rank is not None`。
- **回归验证**：`test_wave2_bulk_t3`、`test_panel`、`test_panel_trace`、`test_panel_auto_team`、`test_panel_custom_team` 全部通过。

### 78. [一般缺陷 / 榜单与模型目录缓存并发安全] 非原子写盘、固定 `.tmp` 跨进程冲突、`None`/`bool` 榜单崩溃与未来时间戳永不过期
- **涉及文件**：[panel_ranking.py](file:///d:/Projects/VibeBaton/src/vibebaton/panel_ranking.py)、[model_catalog.py](file:///d:/Projects/VibeBaton/src/vibebaton/model_catalog.py)、[test_wave2_bulk_t3.py](file:///d:/Projects/VibeBaton/tests/test_wave2_bulk_t3.py)
- **执行角色**：`bulk_worker`（`dsh_opencode:deepseek-v4.1-flash@max`）+ `L0` 回归核验
- **问题根因与复现**：`panel_ranking` 直接 `write_text` 非原子截断写盘、`model_rank` 遇到 `boards: null` 或布尔名次报错且未捕获 `RecursionError`；`model_catalog._write_cache` 使用固定 `.tmp` 后缀导致多进程并发同步互相覆盖；两处缓存遇到系统时钟回拨留下的未来 `fetched_at` 永不刷新。
- **修复方案**：两处缓存均改为随机临时文件 `tempfile.mkstemp` + `os.replace`（拦截符号链接并清理失败残留）；补齐 `model_rank` 类型与 `RecursionError` 防护，并将 `fetched_at > now + 60` 视为过期重拉。
- **回归验证**：`test_wave2_bulk_t3` 与 `test_model_catalog` 全部通过。

### 79. [一般缺陷 / 实时接力图节点误报警告与全局状态串写] 施工页只读接力图所有非宿主节点误报「未配置」三角警告且与实验室共享模块级单例
- **涉及文件**：[CanvasWorkspace.tsx](file:///d:/Projects/VibeBaton/web/src/components/CanvasWorkspace.tsx)、[BatonNode.tsx](file:///d:/Projects/VibeBaton/web/src/components/nodes/BatonNode.tsx)、[GuidedLiveCanvas.test.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/GuidedLiveCanvas.test.ts)
- **执行角色**：`critical_executor`（`codex_sub:gpt-6.2-sol@max`）+ `L0` 回归核验
- **问题根因与复现**：`CanvasWorkspace` 使用模块级 `workspaceReadiness` 单例（初始仅含 `host_native`）；施工页 `GuidedLiveCanvas`（只读运行图）不挂载实验室 `RightInspector`，导致所有模型节点被判为 `'missing'` 并渲染虚假警告三角，且访问实验室会反向改写全局状态。
- **修复方案**：在只读运行图模式下隐藏提供方发车前预检徽标并隔离实验室就绪态，保留可编辑工作流实验室的完整提供方体检展示。
- **回归验证**：`GuidedLiveCanvas.test.ts`、`CanvasWorkspace.test.ts` 与无头浏览器实测通过。

### 80. [一般缺陷 / 工作流实验室拖拽失效] 节点面板设置拖拽源但画布缺少 `onDragOver` / `onDrop` 放置处理器
- **涉及文件**：[CanvasWorkspace.tsx](file:///d:/Projects/VibeBaton/web/src/components/CanvasWorkspace.tsx)、[LeftSidebar.tsx](file:///d:/Projects/VibeBaton/web/src/components/LeftSidebar.tsx)、[CanvasWorkspace.test.ts](file:///d:/Projects/VibeBaton/web/src/components/CanvasWorkspace.test.ts)
- **执行角色**：`critical_executor`（`codex_sub:gpt-6.2-sol@max`）+ `L0` 回归核验
- **问题根因与复现**：`LeftSidebar` 为每个节点项写入 `application/vibebaton-node` 拖拽数据并设置抓手光标，但 `CanvasWorkspace` 未注册任何拖放事件回调，导致拖入画布松手后无任何反应。
- **修复方案**：在可编辑实验室模式下为 `CanvasWorkspace` 补齐 `onDragOver` 与 `onDrop`，校验合法 `NodeType`、经 `screenToFlowPosition` 换算画布落点坐标，并复用点击新增节点的默认配置与退出回放逻辑。
- **回归验证**：`CanvasWorkspace.test.ts` 与无头浏览器原生拖放落点实测通过。

### 81. [一般缺陷 / 多层抽屉与模态框焦点及 `Escape` 穿透] 叠层按一次 `Escape` 同时关闭两层浮层及独立节点抽屉缺少焦点接管与恢复
- **涉及文件**：[NodeDetailDrawer.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/NodeDetailDrawer.tsx)、[GlossaryDrawer.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/GlossaryDrawer.tsx)、[SettingsCentre.tsx](file:///d:/Projects/VibeBaton/web/src/components/settings/SettingsCentre.tsx)、[Modal.tsx](file:///d:/Projects/VibeBaton/web/src/components/ui/Modal.tsx)、[OvernightBriefingDialog.tsx](file:///d:/Projects/VibeBaton/web/src/components/guided/OvernightBriefingDialog.tsx)、[GuidedTourOverlay.tsx](file:///d:/Projects/VibeBaton/web/src/components/tour/GuidedTourOverlay.tsx)、[NodeDetailDrawer.test.ts](file:///d:/Projects/VibeBaton/web/src/components/guided/NodeDetailDrawer.test.ts)
- **执行角色**：`critical_executor`（`codex_sub:gpt-6.2-sol@max`）+ `L0` 回归核验
- **问题根因与复现**：在验收页打开独立 `NodeDetailDrawer` 后再打开设置中心或术语表时，顶层 `<dialog>` 处理 `Escape` 未阻断冒泡且底层全局 `keydown` 监听未避让打开的 `<dialog open>`，导致按一次 `Escape` 两层浮层同时关闭；且独立 `NodeDetailDrawer` 打开时未移入焦点、关闭时未归还焦点。
- **修复方案**：顶层 `<dialog>` 与导览浮层处理 `Escape` 时调用 `event.stopPropagation()`；独立 `NodeDetailDrawer` 在存在 `dialog[open]` 时忽略 `Escape`，并在打开时移入焦点、关闭时将焦点归还触发控件。
- **回归验证**：`NodeDetailDrawer.test.ts` 与无头浏览器叠层实测通过。

---

## 阶段三：全量四道门禁验收与双副本自举运行器收口汇总

- **自举模型分工（原生 `.bootstrap-runner` 驱动）**：
  - **`L0` 架构审计、交叉核验与总控把关**：`agy_sub:gemini-4-carbon@medium`
  - **`L3` 并发批量执行（4 路并发）**：`dsh_opencode:deepseek-v4.1-flash@max`（OpenCode Go 通道，负责 `BULK-T1`–`BULK-T4` 领域、图引擎、会诊榜单与前端组件独立一般缺陷修复）
  - **`L2` 核心执行**：`codex_sub:gpt-6.2-sol@max`（负责 `CORE-T1`、`CORE-T2` 跨模块计费/配置/Schema/CLI/TOML 编辑器及前端画布拖放、就绪徽标隔离与叠层焦点管理）
- **累计修复规模**：
  - 在前序第 `1`–`40` 项修复基线之上，本轮累计发现、复现、编写红绿灯回归并逐项修复 **第 `41`–`81` 项（共 41 组新增问题）**：
    - **阶段一（第 `41`–`62` 项，共 22 组）**：高危安全漏洞与严重状态机/死锁/白屏崩溃缺陷（含 CLI 模板与 `.cmd` 垫片参数注入、CWD 同名二进制劫持、AppleScript/PowerShell 目录选择引号逃逸、仓内/仓外符号链接与 NTFS 联接越界、工作树 `GIT_*` 污染与冲突解决分离头指针保护、CSRF 空表单预检绕过与 `Sec-Fetch-Site`、案例导出四层脱敏盲区与 JS 栈 ReDoS、远端响应字节上限与协议校验、死进程执行锁零表结构改动自动回收、前端链接协议白名单与原型链键名崩溃修复等）。
    - **阶段二（第 `63`–`81` 项，共 19 组）**：一般功能、计费对账、思考强度升档、有界环校验、RFC 就绪度评分、CLI `promote-seed` 忽略规则与历史备份裁剪、TOML 点分表头/多行值写回、实时画布节点虚假警告消除、工作流实验室节点拖放落点及多层浮层 `Escape`/焦点归还修复。
- **全量四道门禁与自举同步实测结果**：
  1. **Python 后端全量测试（含标准库零依赖守卫 `test_stdlib_only`）**：发现 **`1,441` 项测试**（`1,433 passed, 8 skipped, 0 failures, 0 errors`）。
  2. **Studio 前端全量单元测试（Vitest）**：**`106` 个测试文件 / `1,385` 项用例全部通过**（含样式令牌契约、工作流实验室隔离契约、双语键位与纯度契约）。
  3. **TypeScript 类型检查（`npx tsc --noEmit`）**：`0` 错误（退出码 `0`）。
  4. **Studio 生产构建（`npm run build -- --configLoader runner`）**：`1,856` 模块编译通过（零残留 `tsconfig.tsbuildinfo`）。
  5. **双副本自举镜像同步（`python -m vibebaton promote-seed --dest .bootstrap-runner`）**：已同步最新源码、内置 `.bootstrap-runner/.gitignore`、自动裁剪仅保留最新 2 份 `.previous-*` 回退副本，并通过 `.bootstrap-runner` 实测 `doctor`（`bulk_worker` 与 `critical_executor` 真实模型联通）及 `mcp` `baton_health`（HTTP 提供方精准探测）。
