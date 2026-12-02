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
