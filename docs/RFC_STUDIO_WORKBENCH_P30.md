# VibeBaton Studio Workbench, Phase 30: 新手上路（DSH 与 DeepSeek 官方密钥，引导第一步通用改进）

- **状态**：已立项（2026-12-13，用户确认「立项并施工」）。草稿共 6 版，经 Fable 5.2 Medium 对照代码复核三轮，分别查出 5、3、2 项与现有代码不符或自相矛盾的地方，都已改掉；第 6 版的修订没有再复核。Phase 29.1 的规范归档为 `docs/RFC_STUDIO_WORKBENCH_P29_1.md`。回退标签 `pre-rfc-p30-20261213`。
- **来源**：用户 2026-12-13 的场景与决定。场景是只有 DeepSeek 官方接口密钥的新人。决定是先以 DeepSeek Harness（DSH）为准，没有 DSH 就引导安装，WorkBuddy 留到后面，界面文案不能有 AI 味，不能为了新人牺牲其他用户的体验，引导界面要通用。
- **代码事实**：按 `main`（`420cc43`）核对；立项时 `main` 是 `eecdf74`，多出的一个提交是别的会话的运行归档功能，不涉及本期要改的函数。实现与审查以符号名为准。
- **施工方式**：由宿主会话定计划、派子代理施工并做终审（`docs/UPCOMING_PHASES_PLAN.md` 8.2），不自举。
- **期次编号**：本期占用 Phase 30。「默认模型机制」草稿（`docs/RFC_STUDIO_WORKBENCH_P30_DRAFT.md`，文件名未改）顺延为 Phase 31 建议，助手第一批顺延为 Phase 32 建议。

## 动机

只有 DeepSeek 官方密钥的人现在跑不起来一次工作流。逐项核对的结果：

1. **没有对应的提供方**。随产品发布的 `baton.example.toml` 里与 DSH 有关的只有 `dsh_opencode`，它用补丁文件 `presets/dsh-headless-opencode-go.patch.yml` 把 DSH 指到 OpenCode Go，用的是 `OPENCODE_API_KEY`。`dsh_deepseek` 这个名字只出现在 `credentials.PROVIDER_KEY_MAP`、`model_catalog.py`、`report.py`、`case_export.py`、测试夹具和前端演示数据里，没有任何地方把它定义成提供方。
2. **Studio 里保存的密钥到不了 DSH**。`cli_runner.invoke_provider` 给命令行提供方只注入 `PROVIDER_OPTIONAL_KEY_MAP` 里的密钥（只有 `claude_sub`）。`credentials.resolve_env_for_provider` 会读 `PROVIDER_KEY_MAP`，但除基准脚本外没有调用方。`dsh_opencode` 现在能用，靠的是补丁里打开的 DSH 本地凭据（`~/.dsh/.credentials.yaml`）或进程环境变量。
3. **内置目录里 `dsh_deepseek` 的型号是旧的**。DeepSeek 官方接口现在只接受 `deepseek-flash` 和 `deepseek-v4-pro`。内置目录给 `dsh_deepseek` 列的是 `deepseek-v4-pro`、`deepseek-v4-flash`、`deepseek-reasoner`、`deepseek-chat`，`TIER_RECOMMENDATIONS` 的 L3 推荐的是 `deepseek-v4-flash@high`。
4. **厂商探测读不到已保存的密钥**。`model_catalog._vendor_probe_env` 用 `creds.get("env", {})` 读 `_read_local_credentials` 的返回值，而后者返回的是平铺的键值表。只有密钥在进程环境变量里时才会探测 `https://api.deepseek.com/models`。
5. **规范整理和助手的只读调用只认 `dsh_opencode`**。`rfc_format.py` 与 `assistant_cli.py` 里的判断是 `tool == "dsh" and provider.name != "dsh_opencode"` 就拒绝，只读参数里写死了 OpenCode Go 的补丁文件。
6. **引导第一步里没有填密钥的地方**。填写密钥只能去「设置 → 提供方」（`CredentialSettings.tsx`）。没有任何就绪工具时，`_next_step_notes` 提示安装的是清单里排第一的未安装工具（Claude Code），不是 DSH。
7. **缺 Node.js 时没有出路**。`prereq_missing` 的行只显示「需要先安装 node」，没有按钮，也没有下载地址。
8. **安装成功后不重新检测**。DSH 装好后，前端把它在本地标成「需要登录」并高亮登录按钮，而 DSH 用密钥不需要登录。
9. **DSH 装好就算就绪，不看密钥**。DSH 没有登录检查，`cli_registry._scan_entry` 在版本命令成功时就把它标为 `ready`。`build_recommended_lineup`、`workflow_recommend.build_readiness_snapshot` 和前端的 `availableLineupProviders` 都据此把 DSH 名下的提供方算作可用。只有 DeepSeek 密钥时，批量角色仍会被分给 `dsh_opencode`。
10. **发车时按提供方找型号会报错**。`web_server._lineup_overrides` 对全部角色调用 `cli_registry.lineup_model_overrides`，后者要求配置里已有角色或备用引用过该提供方，否则抛 `ValueError`。示例配置里没有任何角色引用 `dsh_deepseek`，即使前端给每个角色都带了型号，发车仍返回 400。

已实测的事实（2026-12-13，本机 DSH 0.2.2-rc.5，临时仓库）：

- 不带任何补丁、只给 `DEEPSEEK_API_KEY` 环境变量，`dsh --profile headless --json --permission-mode workspace-write --approval-policy never -` 能在工作目录里写出文件，输出的事件格式与 `_parse_dsh_output` 现在解析的一致。
- 只覆盖 `agent-default-model` 一项的补丁（`provider: deepseek-official`，型号和强度取自 `VIBEBATON_MODEL`）能选型号和强度。`deepseek-v4-pro@high`、`deepseek-flash@max` 通过；不支持的强度报 `UNSUPPORTED_REASONING_EFFORT`，不存在的型号报 `INVALID_REQUEST`，退出码都是 1。
- npm 上有 `@deepseek-ai/dsh`，版本与本机相同。工具清单里 DSH 的安装命令 `npm install -g @deepseek-ai/dsh` 可用。

## Goals

1. 只有 DeepSeek 官方密钥和 DSH 的用户，能在 Studio 里从引导第一步走到发车，规划、执行、评审都由 `dsh_deepseek` 承担。
2. 引导第一步对所有工具一视同仁地补齐三件事：缺前置条件时给下载入口，安装后以重新扫描的结果为准，密钥可以当场填写。不为任何厂商单开入口。
3. 工具装好了但缺密钥时，界面如实显示，不报就绪。
4. 现有用户的推荐阵容、就绪判断和调用方式不变。

## Constraints

本期不改引擎调度，不改 SQLite 表结构，不新增接口路由。`src/vibebaton/` 只用 Python 标准库。不接入 WorkBuddy、火山方舟或其他厂商。

### 1. 提供方 `dsh_deepseek`

1. `baton.example.toml` 在 `[providers.dsh_opencode]` 之后新增 `[providers.dsh_deepseek]`。除 `command` 外各字段与 `dsh_opencode` 相同。`command` 为 `["dsh", "--profile", "headless", "--patch", "{package_root}/presets/dsh-headless-deepseek.patch.yml", "--json", "--permission-mode", "workspace-write", "--approval-policy", "never", "-"]`。各角色的 `provider`、`model`、`fallback` 不改。
2. 新增 `presets/dsh-headless-deepseek.patch.yml`，只覆盖 `agent-default-model`：

   ```yaml
   - id: agent-default-model
     config:
       provider: deepseek-official
       model: !!js (process.env.VIBEBATON_MODEL || 'deepseek-flash').split('@')[0]
       reasoningEffort: !!js (process.env.VIBEBATON_MODEL || '').split('@')[1] || 'high'
   ```

   不打开 DSH 的本地凭据。密钥只走环境变量。
3. `presets/cli_registry.json` 的 `dsh` 条目：`provider_ids` 改为 `["dsh_opencode", "dsh_deepseek"]`，`env_keys` 改为 `["OPENCODE_API_KEY", "DEEPSEEK_API_KEY"]`。原有的排在前面。`command_template` 不改。`opencode` 条目不改。

### 2. 密钥送达

1. `cli_runner.invoke_provider` 调用命令行提供方时，除现有的可选密钥外，再注入它在 `PROVIDER_KEY_MAP` 里的必需密钥。注入条件与现有的可选密钥相同（只给接受 `extra_env` 的执行器）。合并顺序是：必需密钥、可选密钥、调用方传入的 `extra_env`，后者覆盖前者。
2. 只注入别处拿不到的密钥：环境变量里已有的不注入；提供方用 DSH 本地凭据（见第 5 节第 1 条的表）且密钥名已登记在 `~/.dsh/.credentials.yaml` 的 `refs` 里的不注入。靠 DSH 本地凭据的现有用户因此子进程环境变量不变。
3. 读取本地凭据失败（`OSError`、`ValueError`）时按没有密钥继续，不让调用失败。容错写在 `invoke_provider` 里。

### 3. 只读调用

`rfc_format.py` 与 `assistant_cli.py` 里对 DSH 的限制，从「只认 `dsh_opencode`」改为认 `dsh_opencode` 和 `dsh_deepseek`。只读参数里的补丁文件按提供方取：`dsh_opencode` 用现有文件，`dsh_deepseek` 用新文件。两处共用一份对照，不各写一遍。其他名字的 DSH 提供方仍然拒绝。会审、头脑风暴、诊断走的 `panel_isolation.read_only_cli_flags` 按可执行文件名匹配，已经支持 `dsh_deepseek`，不改。

### 4. 型号、强度与推荐

1. 内置目录里 `dsh_deepseek` 的型号改为官方接口现在接受的两个：`deepseek-v4-pro`（`latest`、`standard`，排序不变）和 `deepseek-flash`（`latest`、`eco`，排在 `deepseek-v4-pro` 之后，沿用被删的 `deepseek-v4-flash` 的排序位）。排序决定兜底时高档位选到 `deepseek-v4-pro`。`deepseek-v4-flash`、`deepseek-reasoner`、`deepseek-chat` 三行删除。`deepseek-v4.1-flash` 与 `dsh_opencode` 的两行不动。
2. `dsh_deepseek` 的强度不再靠公开行情推断（从 `_FEED_EFFORT_PROVIDERS` 里去掉），改为内置的固定表，在 `model_catalog._provider_efforts` 里为它加一个分支，来源标成 `cli_models`。表的内容由施工第一步实测得出：对两个型号分别用 `low`、`medium`、`high`、`xhigh`、`max` 各调一次 DSH，退出码为 0 的进表。已知 `high` 与 `max` 两个型号都通过。实测结果写进 LOG。
3. `TIER_RECOMMENDATIONS` 里 L3 现有的 `dsh_deepseek` 条目：型号改为 `deepseek-flash`，强度 `max`。L0、L1、L2 不加条目。这几档现在都没有 DSH 系的条目，加了会让两把密钥都有的 DSH 用户从 `dsh_opencode` 被换到 `dsh_deepseek`。只有 `dsh_deepseek` 可用时，这几档走现有的兜底（`_provider_tier_fallback`），选到 `deepseek-v4-pro`，强度是归一后的结果。前端离线兜底的内置目录（`GuidedSetupStep.tsx` 的 `BUILTIN_MODEL_CATALOG`）与 `crossReview.ts` 的型号镜像里若有被删的三个型号，同步改掉。前端内置目录里 `dsh_deepseek` 要同时有这两个型号，与后端一致。
4. `model_catalog._vendor_probe_env` 改为正确读取本地保存的密钥。环境变量仍然优先。
5. `report._infer_provider_from_model` 等按型号猜提供方的地方不改。

### 5. 就绪判断与发车

1. **一个共用的判断**。`credentials.py` 新增纯函数，输入是提供方名、已到位的密钥名集合、DSH 凭据文件 `refs` 里的键名集合，输出布尔值。规则对所有提供方相同：
   - 不在 `PROVIDER_KEY_MAP` 里的提供方：真。
   - 在表里的：必需密钥都在已到位集合里时为真。
   - 用 DSH 本地凭据的提供方：必需密钥都在 `refs` 键名集合里时也为真。哪些提供方用 DSH 本地凭据，用 `PROVIDER_KEY_MAP` 旁的一张表列出，现在只有 `dsh_opencode`（它的补丁文件把 `credentials` 设为启用）。不解析补丁文件。
   - 读 `refs` 键名是另一个函数，是全仓唯一读这份文件的地方。路径的取法：传入的参数优先，其次环境变量 `VIBEBATON_DSH_CREDENTIALS`，最后 `~/.dsh/.credentials.yaml`。只按行匹配 `refs` 一节下的键名，不读值，不引入 YAML 解析，读不到按空集合。
   - 测试隔离：`scripts/run_tests_parallel.py` 给每个测试进程把 `VIBEBATON_DSH_CREDENTIALS` 设成一个不存在的路径。专门测 `refs` 的用例传入临时文件。串行跑（`python -m unittest discover`）时要自己设这个变量，写进 `AGENTS.md` 的验证一节。
2. 下面三处都用它，口径一致。已到位的密钥名用扫描结果的 `http_api_keys_present`（`_scan_keys` 已包含全部 `SUPPORTED_KEYS`）。`refs` 键名由用到它的函数自己调用上面的读取函数，是可缺省的参数，现有的调用方（`build_readiness_snapshot` 有 6 处、`build_recommended_lineup` 有 2 处）不用改：
   - `cli_registry._provider_runnable`：命令行提供方除现有条件外，还要求上述判断为真。
   - `workflow_recommend.build_readiness_snapshot`：登记在工具清单里的命令行提供方，就绪除了看扫描状态，还要求上述判断为真。
   - 扫描接口（`POST /api/cli-registry/scan`）的响应增加两个字段，都在读取扫描缓存之后现算，不写进缓存：
     - `lineup.providers_ready`：通过 `_provider_runnable` 的提供方与有密钥的接口提供方。前端的 `availableLineupProviders` 有这个字段时用它过滤（现有按 `dsh_opencode` 名字写的那一处分支随之删除），没有时按现有逻辑。
     - 每个工具条目的 `keys_needed`（字符串数组）：工具状态为 `ready`、配置里与它匹配（`_matches_driver`）的提供方至少有一个、且没有一个通过上述判断时，列出这些提供方的必需密钥名，按清单里 `provider_ids` 的顺序。其余情况为空数组。数组里的密钥是「任一即可」。
3. `status` 的取值和判定不改。`rescan_drivers` 不带新字段。`keys_needed` 的计算放在 `cli_registry.py`，匹配工具与提供方的函数（现在是 `workflow_recommend._matches_driver`）挪到 `cli_registry.py`，`workflow_recommend.py` 改为引用它，避免反向导入。
4. `web_server._lineup_overrides`：已经在 `model_overrides` 里的角色不再交给 `lineup_model_overrides`。
5. `_next_step_notes` 增加两条，现有各条的顺序不变。函数增加可缺省的参数来接收 `keys_needed` 和已到位的密钥名：
   - 排在「登录」之后、「安装」之前：有工具的 `keys_needed` 不为空时，提示填写其中的密钥，多个用「或」连接。
   - 「安装」和「先装前置条件」两条选工具时，在未安装的工具（`missing` 与 `prereq_missing`）里，名下有提供方密钥已到位的优先，其次按现有顺序。选中的工具名下有密钥已到位时，「安装」一条不带「然后登录」（文案表第 9 条）。先填了密钥的用户因此被引到对应的工具。
   - 现有「填写密钥」那一条的文字去掉「在凭据面板中」。

### 6. 前置条件的下载与一键安装

对清单里登记的每个前置条件做法相同，不为某个工具单写。

1. **数据进清单**。`presets/cli_registry.json` 顶层新增 `prereqs` 数组，每项有 `id`（与 `PREREQ_BINARIES` 的键一致）、`name`、`url_en`、`url_zh`、`install`（按平台给安装命令，键为 `win32`、`darwin`，可缺）。本期登记两项，其中 Python 只给下载链接：
   - `node`：名称 Node.js，地址 `https://nodejs.org/en/download` 与 `https://nodejs.org/zh-cn/download`。Windows 用 `["winget", "install", "--id", "OpenJS.NodeJS.LTS", "-e", "--source", "winget", "--accept-source-agreements", "--accept-package-agreements", "--disable-interactivity"]`，macOS 用 `["brew", "install", "node"]`。
   - `python`：名称 Python，两个地址都是 `https://www.python.org/downloads/`，不给安装命令。Studio 自己靠 Python 运行，这一项不会缺；清单里唯一依赖它的工具还需要 pipx，装了 Python 也装不上。
   - Linux 不给安装命令，只有下载链接。
   - 加载清单时校验：`id` 必须在 `PREREQ_BINARIES` 里，安装命令必须通过 `validate_install_recipe`，地址必须以 `https://` 开头。工具条目用到、而 `prereqs` 里没有登记的前置条件（现在没有）只显示现有的说明文字。
2. **扫描结果带上前置条件的状态**。扫描响应增加 `prereqs` 数组，每项有 `id`、`present`、`install_cmd`、`can_install`。`install_cmd` 是服务端所在平台的安装命令，没有时为 `null`。`can_install` 为真的条件是 `install_cmd` 不为空、并且它的第一个词（`winget`、`brew`）能在本机找到。名称和下载地址由清单接口（`GET /api/cli-registry`）返回。与 `providers_ready` 一样在读取扫描缓存之后现算。
3. **安装**。沿用 `POST /api/cli-registry/install`，请求体可以给 `prereq`（前置条件的 `id`）代替工具的 `id`，两者只能给一个，仍要求 `confirmed: true`，仍只允许桌面身份。命令只取自清单，执行方式与 `run_cli_install` 相同（不经 shell、无窗口、15 分钟超时、返回输出末尾），两者共用同一段执行代码。响应的形状不变，`id` 填前置条件的 `id`。当前平台没有安装命令时返回 409，不执行任何命令。
4. **装完后让本进程找得到**。Windows 上新增一个刷新函数：从注册表读取系统与用户的 `Path`，用 `winreg.ExpandEnvironmentStrings` 展开其中的变量，把 Studio 进程环境变量里没有的目录追加到 `PATH` 末尾。只追加，不删除、不调整顺序；比较时忽略大小写和末尾的斜杠。`winreg` 在函数内按平台导入。调用时机有两处：前置条件或工具安装成功之后；强制扫描之前。后一处让走下载链接手动安装的用户点「重新扫描」也能生效。之后清掉扫描缓存。其他平台不刷新。
5. **界面**。工具行处于 `prereq_missing` 时，在现有的「需要先安装」说明旁，对每个缺少的前置条件显示：
   - 下载链接（文案表第 1 条），地址按界面语言取。
   - `can_install` 为真时再显示安装按钮（第 2 条）。点击后走现有的 `InstallConfirmPopover`。弹层改为由调用方传入标题、说明和命令：工具安装传现有的文字和 `driver.install_cmd`，前置条件传第 3、4 条和扫描结果里的 `install_cmd`。确认后才执行。
   - 安装成功后重新扫描一次。扫描结果里该前置条件仍然不在时，显示第 5 条。
   - 安装失败时沿用弹层现有的失败显示，下载链接保留。
6. 同一个前置条件挡住多个工具时，每一行都显示同样的入口。

### 7. 引导第一步的通用改进

都改在现有的工具列表和密钥列表上，对每个工具、每把密钥行为相同。不新增卡片，不新增步骤。「设置 → 提供方」共用工具列表，第 1、3 条和第 6 节在那里同样生效。

1. **安装后重新扫描**。任何工具安装成功后，对工具列表重新扫描一次（不同步型号目录）。扫描结果里该工具的 `keys_needed` 不为空时，按第 3 条显示。其余情况与现在相同：行状态显示为「需要登录」并高亮登录按钮，直到下一次扫描。
2. **密钥当场填写**。引导第一步现有的密钥列表（`ProviderTools.tsx` 里 `!providersOnly` 的那一组）里，凭据接口返回的密钥改成可编辑的行，复用设置页 `CredentialSettings` 的行与行为（设置、替换、清除、校验）。列表里其余的密钥名（如 `DASHSCOPE_API_KEY`、项目自定义接口的密钥名）保持只读显示。保存或清除成功后重新扫描一次。锚点 `settings-credentials` 只在设置页保留。保存接口仍只允许桌面身份，被拒绝时沿用组件现有的错误提示。该组的说明文字（`settings.envHelp`）若与新行为不符，同步改。
3. **缺密钥的状态**。工具条目的 `keys_needed` 不为空时，行内状态显示文案表第 6 条和密钥名（多个用「或」连接），不显示「已就绪」。「是否就绪」收成一个共用的判断（状态为 `ready` 且 `keys_needed` 为空），工具计数（含 `CliSummaryBar.tsx`）、筛选（`filterDrivers`）、「未核实登录」提示都用它。

密钥的值不写入日志、事件，不出现在错误提示里。外部链接用现有的外链写法（新窗口、`rel="noreferrer"`）。

### 8. 文案

中文遵守用户给的 8 条规则：不用第二人称服务腔，不用「这个、这里」之类的指示词，不用问答式和口语，不用分号、冒号、破折号拼长句，不解释显而易见的操作，不安抚不拟人，用通用术语，标题和状态末尾不加句号。英文纯 ASCII。任何字符串里不出现「opencode」（现有 i18n 测试的要求）。

| # | 位置 | 中文 | English |
|---|---|---|---|
| 1 | 前置条件的下载链接 | 下载 {名称} | Download {name} |
| 2 | 前置条件的安装按钮 | 安装 {名称} | Install {name} |
| 3 | 安装确认弹层标题（前置条件） | 安装 {名称} | Install {name} |
| 4 | 安装确认弹层说明（前置条件） | 执行后将接受软件包的许可协议，系统可能要求确认权限 | Running it accepts the package license terms. The system may ask for permission |
| 5 | 装完仍未检测到 | 已安装，重启 Studio 后生效 | Installed, restart Studio to use it |
| 6 | 工具行状态 | 缺少密钥 | Key missing |
| 7 | 密钥名之间的连接词 | 或 | or |
| 8 | 下一步提示（后端，缺密钥） | 尚无可用的提供方，需填写 {密钥名} | Nothing is ready yet. Add {key} |
| 9 | 下一步提示（后端，密钥已到位的工具） | 尚无可用的提供方。下一步：一键安装 {名称}。 | Nothing is ready yet. Next step: install {name} (one click). |

`_next_step_notes` 现有各条用的是「下一步：……」的句式，带冒号和句号。第 9 条是现有「安装」一条去掉「然后登录」的变体，句式与它保持一致。第 8 条是新增的，不沿用冒号。现有各条本期只删「在凭据面板中」。安装工具的弹层标题和说明等现有文字不动。其余文字（状态词、密钥的设置与校验）都用现有的键。新增文案很少，不单独请顾问。

### 9. 必须保证与只需接受

**必须保证（违反任一条为阻断项）**：

1. 只有 `DEEPSEEK_API_KEY`（保存在本地凭据里，不在环境变量里）和 DSH、没有 `~/.dsh/.credentials.yaml` 时，扫描返回 `ready=True`，全部角色是 `dsh_deepseek`，型号是 `deepseek-v4-pro` 或 `deepseek-flash`，发车前的就绪检查通过。
2. 上一条的配置下，一次真实调用里 DSH 子进程的环境变量含 `DEEPSEEK_API_KEY`，`VIBEBATON_MODEL` 是所选的规格串。
3. 密钥的值不出现在任何接口响应、事件、日志、报告和错误信息里。
4. 有 DSH、没有任何密钥、没有 `~/.dsh/.credentials.yaml` 时，`dsh_deepseek` 与 `dsh_opencode` 都不被阵容选中，就绪快照里两者都不就绪，DSH 条目的 `keys_needed` 列出两把密钥名。
5. 阵容里每个角色都带型号时，发车不因「提供方没有配置过型号」失败。
6. **现有用户不变**。下列情形里各角色分到的提供方和型号与本期之前逐字相同：没装 DSH 的；装了 DSH 且 `OPENCODE_API_KEY` 在环境变量、本地凭据或 `~/.dsh/.credentials.yaml` 任一处的（不论是否另有 `DEEPSEEK_API_KEY`）。`dsh_opencode` 的命令、补丁文件、型号、强度不变。密钥在环境变量或 DSH 凭据文件里的，子进程环境变量也不变。
7. `dsh_deepseek` 能用于规范整理和助手的只读调用，只读参数含 `--permission-mode read-only` 与新补丁文件。
8. 内置目录、推荐表、强度表里 `dsh_deepseek` 的每个型号与强度组合，都在施工第一步的实测里通过。
9. 前端不按工具名、提供方名、厂商名或前置条件名写分支，差异都来自扫描结果和清单数据。后端按提供方的差异只放在查表的数据里。
10. `src/vibebaton/` 只用标准库。中英文键一一对应，英文纯 ASCII，中文含汉字，没有「opencode」字样，不用 emoji。样式不用原始颜色值。
11. 不新增接口路由。扫描响应只增加 `lineup.providers_ready`、各工具条目的 `keys_needed`、`prereqs` 三处，都不进扫描缓存。安装接口只增加 `prereq` 一个请求字段。保存密钥和安装仍然只允许桌面身份。
12. 已登录 OpenCode 的用户，OpenCode 行不因本期变成「缺少密钥」。
13. 读 DSH 凭据文件的代码只有一处，路径可由参数或 `VIBEBATON_DSH_CREDENTIALS` 指定。
14. 前置条件的安装命令只取自清单，请求里不能带命令或参数。没有 `confirmed: true` 不执行。未登记的 `prereq` 返回 404。清单里不合规的安装命令在加载时就报错。
15. 刷新 `PATH` 只追加目录。已有的目录和顺序不变。测试不读写真实注册表，也不真的运行安装命令。
16. 全量测试的结果不随本机有没有 `~/.dsh/.credentials.yaml` 而变。

**只需接受（不算缺陷）**：

1. 已有自己的 `.baton/baton.toml` 的项目不会自动得到 `dsh_deepseek`，需要手工加上提供方一节。新项目没有本地配置时用的是随产品发布的示例，自动具备。
2. 装了 DSH 但哪里都没有 `OPENCODE_API_KEY` 的用户，`dsh_opencode` 不再算就绪，批量角色改分给别的就绪提供方。它原先被算作就绪，但调用一定失败，所以这是纠正，不是退化。
3. 同时有两把密钥的 DSH 用户，可选提供方里多出 `dsh_deepseek` 一项，会审自动组队可能多选它一席。各角色的分配不变。
4. 只在 Studio 里保存了 `OPENCODE_API_KEY`（环境变量和 DSH 凭据文件里都没有）的用户，调用时现在会带上它。原先这种情况调用会失败。
5. Linux 上前置条件只有下载链接。Windows 上没有 winget、macOS 上没有 brew 时也只有下载链接。Python 只有下载链接。
6. 全部角色用同一个提供方时，执行和评审是同一家模型。本期不提示也不拦。
7. 不做花费预估。
8. 只有接口密钥（没有能改文件的工具）时，`build_recommended_lineup` 仍然报就绪并把执行角色分给接口提供方。这是已有的缺口，另立一期修。
9. 场景模式和会审在只有一个提供方时大概率凑不齐型号和家族（推断，未核实）。默认的引导流程不依赖它们，由验收第 6 条确认。
10. 用命令行发车（`baton run`）的路径不在本期范围。
11. 不改 VibeBaton 自身的安装方式（仍需 Python、Git，前端需自行构建）。安装包另立一期。
12. DeepSeek 官方接口更换型号名后，内置目录要人工跟进。配了密钥且探测成功时，目录会从接口同步到新型号。
13. `baton init` 复制的示例配置里，各角色的默认提供方不变。用命令行的新人需要自己把角色指到 `dsh_deepseek`。
14. 没有 `~/.dsh` 目录的全新电脑上 DSH 首次运行的表现没有实测，由验收第 7 条覆盖。
15. 界面不提供获取密钥的链接。密钥的名称在行内可见。
16. 既没有工具也没有密钥时，下一步提示仍是清单里排第一的工具。填了密钥之后，提示变成对应的工具。
17. 工具安装后显示为「需要登录」的现有做法保留。DSH 在密钥已到位时装好，也会先显示「需要登录」，重新扫描后变为已就绪。
18. 一键安装前置条件没有在缺少它的机器上实测（本机已装 Node.js 和 Python）。winget 安装 Node.js 可能弹出系统的权限确认，由用户自己处理。安装失败或超时时界面显示输出末尾，下载链接仍可用。
19. 一键安装的版本由 winget 或 brew 决定（Node.js 取长期支持版）。
20. 安装前置条件之前已经在运行的守护进程和 MCP 进程看不到新的 `PATH`，要重启它们。
21. 安装超时只结束 winget 进程，它拉起的安装程序可能还在运行。

## Milestones

### M1: 提供方、密钥、目录与就绪判断（后端）

- **范围**：修改 `baton.example.toml`、`presets/cli_registry.json`、`src/vibebaton/cli_runner.py`、`credentials.py`、`rfc_format.py`、`assistant_cli.py`、`model_catalog.py`、`cli_registry.py`、`workflow_recommend.py`、`web_server.py`（只改 `_lineup_overrides`、扫描响应、安装接口三处）、`scripts/run_tests_parallel.py`（只加一个环境变量）、`AGENTS.md`（验证一节加一句）、`docs/guided2/frontend_contract.md`（扫描响应的新字段与安装接口的新请求字段）；新增 `presets/dsh-headless-deepseek.patch.yml`、`tests/test_dsh_deepseek.py`、`tests/test_prereq_install.py`。既有用例只在它断言的行为被本期明确改变时才改：钉住 `deepseek-v4-flash` 的用例；在没有任何密钥时断言 DSH 提供方就绪的用例（`tests/test_workflow_recommend.py` 里至少 4 处，`tests/test_cli_registry.py` 里钉住清单内容和 DSH 阵容的用例），改法是给它们补上密钥或 `refs`，不是放宽断言。
- **第一步**：按 Constraints 第 4 节第 2 条实测强度表，结果写进 LOG，再写代码。
- **交付**：Constraints 第 1 到 5 节，第 6 节第 1 到 4 条。
- **验证**：`python scripts/run_tests_parallel.py test_dsh_deepseek test_prereq_install test_cli_registry test_cli_scan_cache test_credentials test_credential_verify test_model_catalog test_effort_invariants test_workflow_recommend test_workflow_recommend_tiers test_launch_readiness test_guided_api test_web_server test_presets test_report_telemetry test_case_export test_desktop_session test_assistant_cli test_rfc_format_api test_panel_isolation test_workflow_recommend_matrix test_claude_long_lived_token test_stdlib_only test_no_console_window`

### M2: 引导第一步的通用改进（前端）

- **范围**：修改 `web/src/components/guided/GuidedSetupStep.tsx`（含内置目录与 `availableLineupProviders`）、`GuidedWorkbench.tsx`（只把凭据接口方法和提示回调传给引导第一步）、`CliSummaryBar.tsx`、`crossReview.ts`（只在型号镜像含被删型号时）、`InstallConfirmPopover.tsx`（标题可传入）、`web/src/components/settings/ProviderTools.tsx`、`CredentialSettings.tsx`（拆出可复用的行，加保存后的回调与锚点开关）、`web/src/api/client.ts`（清单与扫描的新字段、安装调用可带 `prereq`；这些类型都在该文件里）、`web/src/i18n/messages.ts`、`web/src/data/demoConfig.ts`（只在演示数据与新目录不一致时），以及各自的测试文件。
- **交付**：Constraints 第 6 节第 5、6 条，第 7、8 节，以及第 4 节第 3 条的前端一侧。
- **验证**：`npm --prefix web test`、`npm --prefix web run typecheck`、`npm --prefix web run build -- --configLoader runner`

## Verification & Acceptance Criteria

1. `tests/test_dsh_deepseek.py` 覆盖：示例配置能解析出 `dsh_deepseek`，命令里的补丁文件存在；`invoke_provider` 给 `dsh_deepseek` 注入本地保存的 `DEEPSEEK_API_KEY`，环境变量里已有时不覆盖，读取失败时照常调用；`dsh_opencode` 在密钥位于环境变量或 `refs` 时子进程环境变量与本期之前相同，只在 Studio 里有时得到注入；只读参数按提供方取补丁文件，其他名字的 DSH 提供方被拒绝；`_vendor_probe_env` 读到本地保存的密钥；目录里 `dsh_deepseek` 只有两个型号，强度与固定表一致；推荐表里 `dsh_deepseek` 的规格串都是 `normalize_spec` 的输出。
2. 就绪与发车的用例覆盖：必须保证第 1、4、5、12 条各一例；第 6 条按「没装 DSH」「密钥在环境变量」「在本地凭据」「只在 `refs`」「两把密钥都有」各一例，断言各角色的提供方和型号与改动前的固定结果相同；密钥判断函数的各条规则；读 `refs` 的函数对正常文件、没有 `refs` 一节、文件不存在各一例；`providers_ready` 与 `keys_needed` 的内容，两者不进缓存；就绪快照与 `_provider_runnable` 对同一组输入结论相同；`_next_step_notes` 新增两条的位置与文字，含「只填了密钥、DSH 因缺 Node.js 未安装」时提示先装 Node.js；读 `refs` 的路径按参数、环境变量、默认值的顺序取；扫描结果里没有密钥的值。
3. `tests/test_prereq_install.py` 覆盖：清单里 `prereqs` 的校验（未知 `id`、不合规的命令、非 https 地址各一例）；`install_cmd` 与 `can_install` 在有无命令、有无安装器时的取值；安装接口对 `prereq` 的处理（缺 `confirmed`、未登记、与 `id` 同时给、当前平台没有命令、非桌面身份各一例，成功与失败的响应形状）；执行时不经 shell、参数与清单逐字相同（用假的执行器，不真的安装）；刷新 `PATH` 只追加、不重复、不改顺序、展开变量、忽略大小写和末尾斜杠（注册表读取打桩），非 Windows 不调用，强制扫描前会调用。
4. 前端测试覆盖：`prereq_missing` 的行对每个缺少的前置条件显示名称和下载链接，地址随界面语言变；`can_install` 为真时有安装按钮，为假时没有；点击后弹层显示扫描结果里的命令和前置条件的标题、说明，工具安装的弹层文字不变，确认后带 `prereq` 调用安装接口，成功后重新扫描，仍缺时显示「已安装，重启 Studio 后生效」；清单没有登记的前置条件只显示现有说明；任一工具安装成功后触发重新扫描且不同步型号目录，`keys_needed` 为空时仍显示「需要登录」并高亮登录按钮；引导第一步的密钥列表里凭据接口返回的密钥可设置、替换、清除、校验，其余密钥名只读，保存或清除后触发扫描；设置页的密钥组件行为不变且保留锚点；`keys_needed` 不为空的行显示「缺少密钥」和用「或」连接的密钥名，不计入就绪数，筛选和「未核实登录」提示同口径；`providers_ready` 存在时按它过滤可选提供方，不存在时按现有逻辑。
5. 文案自查：文案表逐条对照 8 条规则；i18n 测试通过。
6. 浏览器走查（终审时由宿主做，临时端口、隔离的用户目录，不动 7860）：
   - 新人路径：没有任何密钥时 DSH 行显示「缺少密钥」；在引导第一步填入 `DEEPSEEK_API_KEY` 后进入就绪状态；用一份很小的需求发车，各角色全部由 `dsh_deepseek` 完成并通过门禁；流程中不要求会审或场景模式。
   - 现有用户路径：用本机现有的用户目录副本打开，推荐阵容与 `main` 上的结果一致，引导第一步除密钥列表可编辑外没有变化。
   - 前置条件：本机已装 Node.js，用临时改写扫描结果的办法看一遍入口和确认弹层，不真的执行安装。
   - 中英文界面各看一遍。
7. 干净环境检查（终审时由宿主做）：把 `USERPROFILE` 指到空目录后运行一次 `dsh_deepseek` 的调用，确认没有 `~/.dsh` 时也能完成。做不到时在 LOG 里写明未验证。

全量门禁：

```bash
python scripts/run_tests_parallel.py --keep-going
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
```

Python 全量在干净的工作树里跑。立项时 `main` 上已有两处不属于本期的失败（`npm run typecheck` 的错误，`test_guided_api.test_change_labels_match_the_studio_copy`），本期以「不新增失败」验收；它们若在施工前被修掉，则以全部通过验收。

## 立项时确认的取舍

用户 2026-12-13 确认。第 3 条是用户改定的，其余按起草时的推荐值。

1. **期次**：本期占 Phase 30，「默认模型机制」顺延为 Phase 31，助手第一批顺延为 Phase 32。
2. **VibeBaton 自身的安装不在本期**。新人仍要先装 Python、Git 并构建前端才能打开 Studio。建议本期合入后紧接着单独做安装包。
3. **前置条件既给下载链接，也给一键安装**（用户 2026-12-13 定）。Windows 用 winget，macOS 用 brew，Linux 只有链接。没有在缺 Node.js 的机器上实测过。Python 只给下载链接：Studio 自己靠 Python 运行，这一项不会缺。
4. **不做单一提供方的提示，不做花费预估**。新人的阵容里执行和评审是同一家模型，评审独立性较弱。加提示会和「未配置独立阵容」的提示叠在一起，建议本期不做。
5. **「只有接口密钥也报就绪」不在本期修**。核对后发现「哪些角色必须改文件」比预想的复杂，而它不在 DSH 这条路上。建议另立一期。
6. **`dsh_opencode` 的两处变化都是纠正**：装了 DSH 但环境变量、Studio、DSH 凭据文件里都没有密钥时，不再算就绪（原先算就绪、运行时失败）；密钥只存在 Studio 里时，调用会带上它（原先不带、运行时失败）。靠环境变量或 DSH 凭据文件的用户完全不变。
7. **各角色的型号**：批量执行用 `deepseek-flash@max`。其余角色走现有的兜底规则，选到 `deepseek-v4-pro`。按强度表为 `high`、`max` 推演，头脑风暴和规划、评审是 `@high`，关键执行是 `@max`。不为 DeepSeek 在高档位加推荐条目，那样会改掉两把密钥都有的现有用户的阵容。
8. **示例配置里各角色的默认提供方不变**。只新增提供方一节。
9. **引导第一步的密钥列表复用设置页的可编辑行**，不另做一套。
10. **两把密钥都有的 DSH 用户会多出一个可选提供方**（`dsh_deepseek`），会审自动组队可能多选它一席。各角色的分配不变。
