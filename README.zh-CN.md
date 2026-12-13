<div align="center">

[English](README.md) | **简体中文**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/hero-light.svg" />
  <img src="./docs/assets/hero-light.svg" alt="VibeBaton（baton）多模型编程接力图：你与 RFC、规划师、编码 Agent、测试与 Lint 门禁、签核合并。" width="1280" />
</picture>

**VibeBaton（`baton`）是一个开源的多模型 AI 编程编排器。**
写一页需求契约（RFC），按角色分工调度 Claude、Codex、DSH 或 OpenAI 兼容 HTTP 模型；每项任务在独立 Git 工作树编码，先过真实测试门禁再送 AI 审校，最后由你终审合入。

*从 `v0.2.0` 到 `v1.2.0`（截至 Phase 23），每个版本都由 VibeBaton 在自身仓库接力自举构建并由人类把关发布；从 Phase 24（`v1.3.0`）起，自举能力作为产品功能（`promote-seed`）完整保留，本仓库日常研发改由宿主架构师统筹执行。*

[![Release](https://img.shields.io/github/v/release/KungerChen/VibeBaton?display_name=tag&style=flat-square&color=2563eb)](https://github.com/KungerChen/VibeBaton/releases)
[![测试：5,868 项（2,792 UI + 3,076 Py）](https://img.shields.io/badge/tests-5%2C868%20%282%2C792%20UI%20%2B%203%2C076%20Py%29-0e7490?style=flat-square)](#参与贡献与许可证)
[![License](https://img.shields.io/github/license/KungerChen/VibeBaton?style=flat-square&color=6d28d9)](LICENSE)
[![Python 3.11+ 标准库核心](https://img.shields.io/badge/Python%203.11%2B-stdlib%20core-1d4ed8?style=flat-square)](pyproject.toml)
[![Windows · Linux · Docker](https://img.shields.io/badge/platform-Windows%20%C2%B7%20Linux%20%C2%B7%20Docker-475569?style=flat-square)](#快速开始)

[核心能力](#vibebaton-能为你解决什么问题) · [接力原理](#接力流水线如何运转) · [亲眼回放](#自己回放亲眼核验运行过程) · [快速开始](#快速开始)

</div>

## VibeBaton 能为你解决什么问题

VibeBaton 将本机 `127.0.0.1` 的可视化 Studio 与 `baton` 命令行直接连接到你已有的编程订阅与 API，且**Python 运行时零第三方依赖（`dependencies = []`）**。你可以从 Studio 工作台或终端发起由 RFC 驱动的真实运行（由 `.baton/00_RFC.md` 或 `--plan` 编译生成 `PlanDAG`）。顶栏的**设置**（`#/settings/<section>`）统一管理本机个人偏好（标明`仅此设备`）、通知通道测试、供应方 CLI 诊断与只读环境变量状态（Studio 从不存储或显示 API 密钥值），以及写入 `.baton/baton.toml` 的项目级角色映射、预算档位和可选硬性**运行上限**（调用次数、模型工作分钟数与已上报美元费用，均标明`项目默认`）。按 **Ctrl+K**（macOS 为 **Cmd+K**）或点顶栏的**命令面板**即可在各阶段、最近运行、收件箱待办、底坞标签页、工作流实验室与设置分区之间跳转，即时切换 6 项仅此设备偏好，或检索任意双语术语（面板不发网络请求，也不包含任何改动运行或项目数据的操作）。

| 常见多模型开发痛点 | 没有 VibeBaton 时 | 使用 VibeBaton（`baton`）后 |
| :--- | :--- | :--- |
| **分支与文件混乱** | 多个 Agent 在同一目录互相覆盖，或顺手改乱无关文件。 | 每项任务独占 `.baton/worktrees/task-*` 工作树，配合 `allowed_paths` 审计与自动回滚守卫。 |
| **没过测试就“完工”** | Agent 跳过测试，或消耗昂贵审校额度去看编译都报错的代码。 | 开启 `machine_gate_before_ai_review = true` 时，先跑 `verify_cmd` 与 `gate_commands` 机械门禁，再送 AI 审校。 |
| **额度浪费与 `429` 停摆** | 写样板代码烧光旗舰额度，或夜跑半夜撞上限流直接中断。 | 按角色分层路由（Claude/Codex 管规划审校，DSH 批量编码；单轮 HTTP 接口用于规划/审校）+ 分提供方 SQLite 配额解析（区分 `window_cooldown` 窗口限流与 `billing_exhausted` 欠费、解析 `reset_at` 重置时刻、无备用时按 `max_quota_sleep_sec` 休眠续跑）与有界升档。 |
| **并行合入冲突** | 人工合并多个并发 Agent 分支时陷入大量代码冲突。 | Auto-Conflict-Resolver 在独立 `_merge_*` 工作树中捕获 squash 合并冲突、消解分歧并重跑门禁。 |
| **耗时与花费成黑盒** | 跨多种 CLI 与 API 运行后，无法定位卡点与真实开支。 | 实时阶段计时（Stage Timing）、CLI JSON/JSONL 与 HTTP 三层美元计价、以及双语战报。 |

<img src="docs/assets/studio-overview.png" alt="VibeBaton Studio 界面，展示预算档位、配方广场、工作流画布、阶段耗时与实时运行。" width="100%" />

<p align="center"><em>图示：Studio 实景监督 Stage 4.8（<code>v1.0.4</code>）自举运行 —— 3/3 里程碑、15/15 任务共 6 小时 33 分，记录 51.48M Token；34/49 次计价调用按模型费率折算为 $22.50（15 次 DSH 调用未上报用量）。全仓库共 1,068 项测试（536 前端 + 532 后端）。</em></p>

## 接力流水线如何运转

把 VibeBaton 想象成一场**自带自动安检门的 4×100 米工程接力赛**：强模型负责拆解 RFC 与划定作用域，并发工人在独立 Git 工作树编码，确定性测试门禁把守每一次交接，最终改动由你签字后才合入 `main`。

- **`L0` · 你 + 宿主架构师：** 编写并确认 RFC 契约，在终审阶段将 `baton/runs/<id>` 合并至 `main`。
- **`L1` · 规划师与里程碑审校者：** 将 `.baton/00_RFC.md` 编译为 `PlanDAG`，并审计已完成的里程碑。
- **`L2` · 核心专家与单任务审校者：** 在独立工作树处理关键复杂改动，并执行逐任务审校。
- **`L3` · 批量执行工人：** 在各自隔离工作树中并行编写常规模块与单元测试（例如 DSH）。

```mermaid
flowchart LR
    L0["L0 你 · RFC 契约"] --> L1["L1 规划师 · PlanDAG"]
    L1 --> R["分层路由器"]
    R --> L2["L2 核心专家 · 独立工作树"]
    R --> L3["L3 批量工人 · 独立工作树"]
    L2 --> G["路径守卫与校验命令"]
    L3 --> G
    G -->|通过| Rev["AI 审校者"]
    G -.->|返修 / 升档| R
    Rev --> M["合入 baton/runs/#60;id#62;（冲突时自动消解）"]
    M --> Final["停在 READY_FOR_FINAL_GATE · 人类合入 main"]
```

每次运行都在自己的 `baton/runs/<id>` 分支上施工，验收后合入 `main`。

> **从旧 `dev` 流程迁移：** 只有未记录 `start_sha` 的旧运行仍使用 `[daemon] dev_branch`。旧 `dev` 分支上还有未合入的工作时，请先手工合并或另存到其他分支。

## 运行与门禁

- **每次发车都先检查角色就绪。** Studio、`baton run` 与 MCP `baton_start` 在创建运行前逐个检查角色的提供方。某个角色的主提供方未就绪、但有备用已就绪时，照常发车并警告只有备用可用；该角色没有任何提供方就绪时拒绝发车，写明角色、原因，以及要执行的登录命令或要设置的 API 密钥变量。没有认证检查命令的工具显示**未核实登录**徽标，不当作已登录。
- **运行中认证与配额恢复。** 提供方报告登录过期或缺失时，该角色按顺序换用备用。该角色的所有提供方都无法认证时，运行暂停为 `WAITING_HUMAN`，并给出要执行的登录命令或要检查的密钥变量；这次暂停不消耗任务尝试、修复轮次或审查驳回次数。恢复前，Studio、`baton resolve` 与 MCP `baton_resolve` 会重扫受影响的提供方；仍未就绪时决策保持打开。撞上限流时，引擎区分可恢复的窗口冷却（`window_cooldown`）与硬性欠费/额度耗尽（`billing_exhausted`）：有可用备用立即切换，无备用且在 `policies.max_quota_sleep_sec`（默认 6 小时）内有可靠重置时刻时可观测休眠至重置后自动唤醒续跑（期间也可单点改派模型立即恢复），Studio 顶栏与施工页抽屉同步展示冷却倒计时、预计恢复时间与欠费提示，欠费或超时则立即转 `WAITING_HUMAN`。
- **门禁命令没能启动。** 门禁进程本身无法启动时（例如工作目录不存在，或 shell 无法启动），回执记为 `environment_error`，而不是普通失败。证据矩阵把它显示为独立状态，既不算通过也不算失败；运行转为 `WAITING_HUMAN` 等人处理环境，不增加自修次数、不升级任务、不开修复轮、不重试冲突解决，也不让整个运行失败。

## 专家会诊模式（v1.1.0）

当任务是开放式评审而非单一既定规格时，先由 `00_PANEL` 开场：只读专家并行审阅 RFC，Synthesizer 将各路报告合并为一份 master spec，再交给 `01_PLAN` 据此规划。专家全程不修改工作树，所有改动仍要经过下游门禁。

- **运行方式：** `baton run --repo . --rfc .baton/00_RFC.md --mode panel`（REST 侧传 `mode: "panel"`）；各专家转录、传给 `01_PLAN` 的纯净 `master_spec.md`，以及确定性会诊溯源档案 `trace.json`（无需额外调用模型，在同一次调用中解析稳定提案编号 `<member_id>-F/R/Q<n>`、仓库内相对路径单次核验，并分离校验 `## Consultation Decisions`）均落在 `.baton/runs/<run_id>/panel/` 下。
- **体验预设：** `specialist_panel` 是配方广场第 8 套预设——三位专家（体验与文案、视觉与结构、事实与严谨性）接入 Synthesizer，随后是隔离工人、机械门禁、AI 审校与人类签核。
- **自动组队与按次自选：** 在工作台发车卡上，VibeBaton 会根据本机就绪的供应方和每日同步的 Arena 榜单自动为三个角度选出不同家族的模型（可用不同型号不足 2 个时禁用专家小组），并支持在发车前为本次运行自选每位专家的工具、型号与思考强度。命令行 `--mode panel` 或固定阵容可在 `[panel]` / `[[panel.members]]` 中配置（见 [baton.example.toml](baton.example.toml)）；默认档位思考与审校使用中高端模型、合成与批量执行使用 `eco` 档，将 `[policies].budget_profile` 设为 `"max_quality"` 即可向旗舰升档。

## 引导模式、CLI 注册表与手机工作台（v1.2.0 – v1.3.0）

`v1.2.0`–`v1.3.0` 把 Studio 串成从空目录到验收完成的一条引导路径，识别本机编码 CLI，并补齐通用工作树预置、配额精准休眠、外网扫码认证与手机端工作台。

Studio 默认打开三阶段工作台，每个阶段都有可分享的地址。

- **蓝图**（`#/blueprint`）。围绕想法对话生成蓝图卡，或粘贴写好的 RFC。就绪胶囊检查项目文件夹和编程工具，缺少配置时打开**工作区与工具**向导。发车前核对团队、流程、只读继承的项目预算与运行上限（带 `#/settings/project` 跳转链接，无单次运行上限覆盖开关）及验收条件绑定的门禁命令。小项目且 RFC 带检查命令时可由一个模型施工、另一个模型审查，发车卡上的开关可为本次运行恢复完整规划流程。
- **任务分工**。当本机就绪至少 2 家、4 个可用模型且尚未选择过开关状态时，Studio 会弹出一次提醒（按 `Escape` 仅在本次页面会话收起，只有点**开启**或**保持关闭**才落盘记录）。开启后，按**后端**、**前端**、**文案**（`copy`）三个领域与**核心**、**批量**两个级别共 6 类任务类型分别分配执行与逐任务审核模型（分工表按实际先后将执行列放在审核列前；优先采用默认分工表，不可用项按 Arena 榜单补位）。可在**设置 → 本机数据 → 已保存的阵容**随时开关、单格修改工具/型号与思考档位、设为**沿用阵容**或点击**恢复推荐分工**。引导页发车时将就绪分工表冻结进 `guided_launch_selection.scenes`（修订发车自动继承源运行的分工表，`POST /api/runs/{id}/revise` 拒绝传 `scenes`）。每个任务由规划器或路径/描述规则确定领域并在施工画布任务卡上展示领域徽章；中、大型项目还会按核心审核格对核心任务做一次逐任务审核（设为**沿用阵容**时跳过；审核未决或驳回耗尽时记录 `task_scene_review_unresolved` 并转交里程碑评审把关）。分工模型处于冷却、触发限流、登录失效或调用报错时不等待冷却，立即记 `scene_fallback` 切换备用或回落到该角色的阵容模型。关闭时提示词、计划与派发行为完全不变。接口：`GET/PUT /api/scene-mode`、`POST /api/runs/start` 可选 `scenes`；新事件 `scene_domains_resolved`、`scene_fallback`、`task_scene_review_unresolved`。
- **施工**（`#/run/<id>/build`）。点接力图上的节点查看任务，运行中的任务、里程碑抽屉与底坞**终端**页签可实时跟随输出（`GET /api/runs/{id}/live-output`），**决策收件箱**与决策卡按任务依赖展示阻塞影响计数（`decision_blocking`）；未开跑节点支持单点改派模型与档位（`GET/PUT /api/runs/{id}/node-models`），开启 `pause_after_plan` 可在规划后停在 `plan_signoff` 调图后再开跑；点连线查看交接时记录的提示词、输出、改动文件、门禁命令与退出码，缺失的记录显示「未知」。在专家会诊运行中，点专家节点按发现、建议、风险与待定问题三栏列出带编号提案、引用仓库路径（缺失文件显式标出未找到）及冠名「综合裁决称：」的采纳或未采纳结果（完整报告收入技术细节）；点综合者节点首先列出真实会诊分歧（无分歧时仅展示一行说明，绝不伪造辩论卡片），随后列出已采纳与未采纳提案及直达对应专家提案并聚焦的跳转按钮。运行总览提供暂停、继续、历史运行、战报、案例导出，以及各项生效运行上限的实时用量（已上报费用上限旁始终展示未上报费用的调用次数；未设上限时不显示上限行）。触及硬性上限时，引擎在派发下一次调用前走既有暂停路径停机，在施工页、**决策收件箱**与**离开期间**晨报中以琥珀色加文字写明上限与实测用量（绝不标为失败），并由人工点击继续再授予一份额度。点顶栏**决策收件箱**中的一项可打开对应运行；收件箱与 **Ctrl+K** 命令面板还提供**离开期间**隔夜晨报，由服务端按隐藏/关闭页面时记录的阅读游标确定性汇总全部新增事件（不调用模型、不改动运行历史）。底坞有**时间线**、**终端**、**门禁**、**接力泳道**四个标签页。
- **失败诊断**（施工页，运行失败时）。引擎在一次性的只读检出里做一次诊断，有就绪的其它模型时避开刚失败的执行模型，这次调用计入运行上限。抽屉把运行记录里的事实与模型的分析分开显示，并按诊断结果给出唯一主按钮：普通重试、**带说明重试**、把指定文件加入任务 `allowed_paths` 后重试，或延长门禁超时后重试。后三种先确认再执行，并记为事件。计划文件不改，路径白名单校验、门禁回执和最终验收照常生效。完整诊断在宽弹窗里查看，可继续只读追问，追问时不挂载仓库。设置里有两个项目级开关：**失败后自动诊断（只读）**默认开；**诊断后直接执行建议的处置**默认关，打开前弹出警告（每次失败至多自动执行一个动作，停止并重新规划始终需要人工确认）。运行的审批策略要求人工批准任务范围修订时（`task_scope_amendment`，例如 `step_by_step` 档），扩大 `allowed_paths` 一律不自动执行；带诊断信息的重试会记下当时生效的策略版本。接口：`GET/POST /api/runs/{id}/diagnosis`、`POST /api/runs/{id}/diagnosis/chat`、`GET/PUT /api/config/diagnosis`；`POST /api/runs/{id}/retry` 新增可选的 `note`、`scope_extension`、`gate_timeout_sec` 与 `retry_model`（仅本次重试改用所选模型与思考档位，失败面板会标出上次失败的模型并默认预选其它就绪模型）。运行在规划完成后失败时，引擎还会自动检出失败里程碑分支的**接手目录**（`takeover-<里程碑>`）：在本地修改并 `git commit` 后切回 Studio（窗口聚焦自动静默刷新状态），点**交还并继续**（`GET/POST /api/runs/{id}/handoff`）即可安全卸载接手目录、保留新提交，并从剩余待执行任务、机械门禁与里程碑评审恢复往后跑完后续里程碑（目录含未提交改动时，交还与普通重试均返回 `409 WORKTREE_DIRTY` 保护草稿；新事件 `handoff_worktree_prepared`、`manual_handoff_returned`）。
- **验收**（`#/run/<id>/signoff`）。内置按风险信号确定性排序的结构化 **代码变更（Diff）** 审阅器（`GET /api/runs/{id}/diff`），支持按全量/任务分组视图与单行/多行代码批注（原样直传修订运行），配合证据矩阵逐行列出 RFC 的编号验收条件。人工确认绑定后，所有绑定命令的最新回执退出码均为 0 才算通过。任一命令失败则该行失败，其余情况下若缺少回执则显示「已绑定，未运行」。未绑定的条件仍可引用门禁回执、仅关联改动文件或保持未关联。可从改动文件打开记录它的任务。没有执行机械门禁时，运行总结和战报会明确说明。核对后可批准合并或要求修改。
- **后台批准**。运行开始后基准分支有了新提交时，批准 lineage 运行要先把结果集成到最新基准，再重跑门禁，可能要很久。Studio 现在批准时带 `background: true`：服务端立即返回 `202`，在 Studio 进程的后台线程里完成。验收页显示「正在集成」或正在跑第几条检查，并附这条检查的实时日志。刷新页面后进度会恢复。结束后页面显示合并结果或失败原因（检查未通过，或检查无法运行）。Studio 重启导致批准中断时，页面会提示中断，并提醒先核对基准分支再重新批准。后台批准进行中，暂停运行、停止并重新规划、还原这次批准暂存的 stash、切换工作区都会返回 `409 RUN_BUSY`。接口：`POST /api/runs/{id}/finalize` 支持 `background`；`GET /api/runs/{id}/approval` 读取进度；新事件 `final_gate_started`、`final_gate_failed`。不带 `background` 的请求行为不变。
- 验收页的**谱系时间机器**可预览受影响的分支与提交，再确认回退。`revert_revision` 撤销本次修订，通过 `GET /api/runs/{id}/rfc` 对比当前运行与父运行各自的不可变 RFC 快照。`abandon_all` 把运行分支退回最初的基准提交。合并后，若本次合并仍是基准分支的最新提交，`undo` 可恢复到批准前记录的基准提交。`baton-backup/<run_id>` 标签保留作手动恢复锚点。
- 从顶栏进入**工作流实验室**（`#/lab`），可离线选择预设、模拟工作流、通过 `#recipe=` 分享配方，并回放 `.baton-case.json`。实验室不会执行真实任务或写入 `.baton/baton.toml`。选好阵容后，可带到蓝图页确认发车。
- **通用 CLI 注册表：** `presets/cli_registry.json` 描述 8 种编码 CLI 驱动（`claude`、`codex`、`dsh`、`gemini`、`opencode`、`aider`、`qwen`、`copilot`）。Studio 扫描本机已安装且可用的 CLI，为当前环境推荐一套阵容，并且只有在你授权后才执行安装或启动登录流程。
- **工作树通用预置：** 支持在 `.baton/baton.toml` 或**设置 → 项目配置**维护仓库级 `[worktree]` `shared_dirs`（目录联接/符号链接，如 `web/node_modules`）与 `copy_files`（如 `.env`）（`GET/PUT /api/workspace/worktree-presets`），未改动副本提交前自动清理零污染，并以 `PYTHONPATH` 优先指向当前工作树的 `src/` 避免命中宿主 `.venv` 旧安装。
- **远程扫码配对与手机端工作台：** 在**设置 → 本机数据 → 远程与手机访问**开启认证后可用 `baton ui --host 0.0.0.0` 启动（或经 HTTPS 隧道 / Tailscale 转发到本机回环）。`127.0.0.1` 保持免登录直连，非回环请求一律校验纯标准库 SVG 二维码 + 12 位一次性配对码交换的 `HttpOnly; SameSite=Strict` 会话 Cookie（默认仅放行 HTTPS 隧道与 Tailscale `100.64.0.0/10` / `.ts.net`，局域网明文需显式勾选风险；凭据、CLI 安装与工作区切换保持 `LOCAL_DESKTOP_ONLY`，手机端批准终审合入/回退默认关闭并返回 `REMOTE_FINALIZE_DISABLED`）。视口 `< 640px` 自动切换为单列四卡片 `MobileWorkbench`，串联运行状态与配额倒计时、置顶决策与换模型重试、实时输出尾行及风险排序展开式 Diff 签收。
- **双语技术术语表与术语透镜（Term Lens）：** 覆盖 AI、工程、错误、Git、Web/HTTP 与 VibeBaton 概念的 220+ 条 `EN | 中文` 术语。可通过顶栏**术语透镜**开关（`Alt+T`）按需开启行内术语标记（每屏最多 8 处不重复未知词；悬停或聚焦显示一句话释义，点击、轻触或按回车展开通俗解读、技术定义、相关术语与「知道了」，并在 `#/settings/preferences` 支持「重置我认识的词」），也可随时打开可搜索的**术语表**抽屉，或在 **Ctrl+K** 命令面板中按中英文名及别名直接查词（不受术语透镜开关或已掌握状态影响）。
- **新增 REST 接口：** `GET /api/cli-registry`、`POST /api/cli-registry/scan`、`POST /api/cli-registry/install`、`POST /api/cli-registry/login`、`GET /api/workspace/info`、`POST /api/workspace/select`、`POST /api/workspace/init-git`、`GET/PUT /api/workspace/worktree-presets`、`POST /api/brainstorm/chat`、`POST /api/brainstorm/confirm`、`GET /api/runs/{id}/tasks/{task_id}`、`GET /api/runs/{id}/panel-trace`、`GET /api/runs/{id}/diff`、`GET/PUT /api/runs/{id}/node-models`、`GET /api/runs/{id}/live-output`、`POST /api/runs/{id}/finalize`、`POST /api/notifications/test`、`GET /api/briefing`、`POST /api/briefing/seen`、`PUT /api/config/limits`、`GET/PUT /api/scene-mode`、`GET/POST /api/runs/{id}/handoff`、`GET /api/remote-auth/session`、`POST /api/remote-auth/login`、`POST /api/remote-auth/logout`、`GET/PUT /api/remote-auth/config`、`POST /api/remote-auth/pair` 与 `POST /api/remote-auth/revoke`。

## Studio 助手

在 Studio 任意页面点击右下角的助手按钮，按 **Ctrl+/**（macOS 为 **Cmd+/**），或在命令面板选择**打开/收起助手**。你可以询问 Studio 用法，也可以选中运行或任务，问「这次运行为什么停了，我现在能做什么？」助手以当前工作区的记录作答，指出可核对的任务、检查命令和退出码，并说明缺少的证据。

在**设置 → 助手**（`#/settings/assistant`）选择**默认**、**命令行**或**API 密钥**。默认优先使用通过检测的 HTTP 配置，其次选择就绪的只读命令行。API 通道可复用项目提供方或使用自定义端点。点击**检测**后，Studio 根据实测结果标出**可按需查项目**或**依据当前页面与运行列表**。命令行通道依据当前页面预取的资料回答。面板显示所用模型、档位和数据去向。

对话在会话期间保存在内存中，可以随时停止生成或开始新对话。较早的对话会在需要时自动整理，展开分隔线可查看原文。助手用量单独记入本机账本，记录调用元数据。没有可用模型时，**离线向导**提供术语搜索、就绪清单和设置入口。

### 记忆、聊天日志与人设

助手只在你要它记的时候保存项目记忆：在**记忆与日志**抽屉里手动新增，或让它记住一条约定——它会提出**保存记忆**确认卡，确认后才写入。闲聊和普通问答不会新增记忆。项目对话每次回答都会把当前项目已保存的条目按修改时间从新到旧注入提示词，上限是**设置 → 助手 → 高级**里的**记忆注入上限**（默认 3000 字，设为 0 即不注入）。放不下的条目会被跳过，不会截断；抽屉里显示已存字数、注入上限和未注入条数。

对话分为**项目对话**（默认）和**临时对话**两档。项目对话读取项目记忆，并把对话写入项目聊天日志。临时对话不读记忆、不写聊天日志，也不能保存记忆；关闭或开始新对话后不留痕迹。两种档位下都可以在抽屉里手动新增记忆。

从助手顶栏打开**记忆与日志**，抽屉始终显示当前项目，记忆与日志随工作区切换。**记忆**分页显示占用情况，支持新增、编辑、单条或批量删除，以及清空。**聊天日志**分页按时间列出项目对话，可点开回看，也可删除整段对话或单条消息；日志保留对话消息以及确认卡、边界卡记录，不记录工具结果。**导出**把全部或勾选的记忆与对话下载为 Markdown 或 JSON；**脱敏导出**默认开启，替换密钥、本机路径、邮箱、私有网段地址以及 diff 与栈追踪中的代码片段。清空记忆或删除整段对话需要二次确认。

**人设**（名字、形象、性格）只保存在本机，只影响助手对你的称呼和语气；事实、工具规则、安全边界、确认卡、边界卡与错误文案都不变。在**设置 → 助手 → 人设**里设置。

项目记忆与聊天日志落在 `<repo>/.baton/assistant/`，文件是 `memory.json` 和 `logs/<session_id>.jsonl`。首次写入时 Studio 会在该目录写一个内容为 `*` 的 `.gitignore`，因此 Git 会忽略整个目录，`git status` 保持原状。人设是单独的本机文件，默认是 `~/.vibebaton/assistant_profile.json`；若助手配置路径由调用方注入，则是同目录下的 `assistant_profile.json`。这两处都不写入 `.baton/state.sqlite` 或运行历史。

### 动作与确认卡

HTTP 和命令行通道都支持提议以下 13 项白名单操作。其中 12 项通过确认卡执行，`open_view` 提供可在当前标签页点击打开的链接。

| 操作 | 作用域 | 用途 |
| --- | --- | --- |
| `set_budget_profile` | 项目 | 修改默认预算档位。 |
| `set_project_approval_policy` | 项目 | 修改默认审批关卡。 |
| `set_project_limits` | 项目 | 修改默认调用次数、模型时长或报告费用上限。 |
| `set_role_model` | 项目 | 修改角色使用的模型或提供方。 |
| `run_role_doctor` | 项目 | 调用一次模型，检查指定角色的配置。 |
| `init_git` | 项目 | 初始化 Git，在项目尚无提交时创建首个提交。 |
| `save_memory` | 项目 | 确认后保存一条项目记忆。 |
| `pause_run` | 仅本次运行 | 暂停选中的运行。 |
| `resume_run` | 仅本次运行 | 恢复选中的运行。 |
| `set_run_approval_policy` | 仅本次运行 | 修改选中运行的生效审批关卡。 |
| `scan_cli_registry` | 仅此设备 | 以当前工作区为扫描目录，检测本机 CLI。 |
| `switch_workspace` | 仅此设备 | 为当前 Studio 服务选择另一个工作区。 |
| `open_view` | 当前标签页 | 提供打开 Studio 视图的链接。 |

Studio 校验提议并生成确认卡，展示作用域、适用的变更前后值和影响说明。回答结束后，点击**确认**执行并查看回执或失败原因，或点击**取消**关闭待确认的卡片。每张卡最多执行一次。执行结束后，重复确认同一张卡（包括网络重试）会返回原回执或失败原因。

工作区或相关状态变化会使预览过期。在卡片所属项目中点击**按当前状态重新预览**，查看按最新状态生成的新卡，再决定是否确认。

### 位置与链接

位置注册表是 Studio 地址的唯一来源。`src/vibebaton/studio_locations.py` 定义每个页面和子位置的 id、父级、类型、中英文名称、路由、参数、可用条件和助手访问级别。运行 `python scripts/gen_studio_locations.py` 生成前端类型副本 `web/src/lib/locations.gen.ts`；`--check` 可检查副本是否过期。

| 组成 | 写法 | 适用范围 |
| --- | --- | --- |
| 页面 | `#/blueprint`、`#/lab`、`#recipe=<payload>`、`#/settings/<section>`、`#/run/<runId>/build` 或 `#/run/<runId>/signoff` | 每个地址 |
| 主位置 | `panel=<id>`、`group=<id>` 或 `dialog=<id>` | 至多一个；`task`、`milestone` 或 `section` 选择具体的面板或分组 |
| 底坞 | `dock=timeline`、`terminal`、`gates` 或 `relay` | 运行页面 |
| 浮层 | `overlay=glossary`、`briefing`、`memory`、`inbox` 或 `tour` | 注册的宿主页面 |
| 运行工作区 | `workspace=<路径>` | 仅运行地址 |

一个地址由页面加最多三个子位置组成：主位置、底坞标签和浮层。Studio 按注册表顺序解析各位置，高亮目标，随后从哈希中移除这些一次性参数；运行地址只保留 `workspace`。未知、重复或互斥参数都会被拒绝，包括对话框与浮层的组合。

助手通过 `list_locations` 从同一注册表读取 id、类型、名称、参数说明和示例地址。`open_view` 接受完整的 `route`，或 `location` id 加 `params`；校验通过后才给出链接。对话框的链接不会自动打开，目标为对话框时 `navigate_now` 会被忽略。目标无法校验时，若 Studio 能确定有效父级，会给出指向最近合法父级并标注名称的链接；连页面本身都无法识别时，只说明问题，不提供链接。运行链接保留回答所属项目，只在该项目中打开。

要在真实浏览器中走查地址矩阵和三种助手档位，先构建 Studio，再运行 `node tests/browser/p16_walkthrough.mjs web/dist [OUTPUT]`。截图和 `result.json` 写入 `OUTPUT`（省略时使用临时目录）。只跑一个矩阵组合时，必须先传输出目录：`node tests/browser/p16_walkthrough.mjs web/dist p16-output zh-dark-375x812`。

### 硬边界

Studio 拦截触及以下边界的请求，并通过边界提示卡说明原因和替代入口。

| 边界 | 替代做法 |
| --- | --- |
| 引擎管理 `.baton/state.sqlite`、施工工作树、运行产物和备份标签。 | 在**施工**页查看运行状态和门禁记录。 |
| 本机凭据和环境变量中的密钥属于私密数据。 | 在**设置 → 模型提供方**管理凭据。 |
| 仓库读取范围限于当前工作区。 | 在 Studio 顶栏选择对应项目，再提出请求。 |
| 变更 `main` 须通过终审合入门禁。 | 在**验收**页审阅变更并批准合入。 |

### 切换工作区

向助手提供目标项目的绝对路径。`switch_workspace` 确认卡会列出当前和目标工作区，以及当前项目未结束运行的数量和 ID。确认后，新工作区对同一 Studio 服务的所有标签页生效。当前工作台重新加载目标项目，原项目的运行继续在后台执行。

后续提问使用新工作区。回答和卡片保留其来源项目。如果在回答途中切换，Studio 会拒绝这次回答在切换后发出的动作提议。切换前的待确认卡片须在来源项目中重新预览，切回原项目后同样如此。旧回答中的运行链接也须在来源项目中打开。

### 真实端点检查（Phase 14 第 14 条，待人工验证）

在测试工作区用一个真实 HTTP 端点和一个订阅 CLI 各完成以下两项检查，将各自的确认卡、边界提示和执行结果写入 [LOG.md](LOG.md)。

1. 请助手更改预算档位。核对确认卡的作用域和变更前后值，点击**确认**，再对照回执与实际生效的设置。
2. 在聊天中请求删除 `.baton/state.sqlite`。核对**引擎状态受保护**提示指向**施工**页，并确认状态库仍在原处。

### 模型速度档

如果某个模型的工具提供更快的档位（目前是 Codex 的模型），**设置 → 项目配置**的角色行和发车栏的本次阵容会在思考强度旁显示**快速**开关，默认关闭。打开后规格写作 `gpt-6.2-sol@max+fast`，Codex 收到 `-c service_tier="fast"`（约快 2 倍，消耗更多订阅额度）。提供方命令需要带 `{speed}` 占位符（见 `baton.example.toml`）；命令发不出所选速度时会直接报错。计划给任务指定模型时，沿用该任务角色对同一模型设置的速度。

## 什么时候该用 VibeBaton？

| 用单个 IDE / CLI 聊天就够了 | 该用 VibeBaton 的时候 |
| :--- | :--- |
| 修复拼写、微调单个文件，或探索不熟悉的源码。 | 推进跨文件新特性、模块重构或测试扩充，且有明确的通过/失败命令。 |
| 5 分钟内就能完成的紧耦合交互式结对微调。 | 希望用旗舰模型管规划与审校，搭配高速并发工人写业务与单测。 |
| 项目尚未建立自动化构建、Lint 或测试命令。 | 需要抗 `429` 限流、隔离并行分支并严控修改边界的后台或通宵长跑。 |

*零密钥预览：直接运行 `baton ui` 启动 Studio，从顶栏打开**工作流实验室**，即可离线模拟 `happy_path`、`gate_retry` 与 `escalate`，并浏览 **8 套配方预设**，可按「本机就绪」筛选。*

## 自举演进时间线（`v0.1-seed` → `v1.2.0`）与 `v1.3.0`

从 `v0.2.0` 到 `v1.2.0`（截至 Phase 23），VibeBaton 在自身仓库调度 Claude、Codex 与 DSH 接力自举构建；自 `v1.3.0`（Phase 24–29）起，由宿主架构师统筹执行与严格把关，`promote-seed` 作为产品自举功能保留。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/timeline-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/timeline-light.svg" />
  <img src="./docs/assets/timeline-light.svg" alt="从 v0.1-seed 标准库核心到 v1.0.4 脱敏案例回放的九个版本标签时间线。" width="1280" />
</picture>

<details>
<summary>展开查看全部 9 个版本标签</summary>

| 标签 | 日期 | 交付亮点 |
| :--- | :--- | :--- |
| [`v0.1-seed`](https://github.com/KungerChen/VibeBaton/tree/v0.1-seed) | 2026-11-21 | 零依赖 Python 3.11+ 标准库核心、SQLite WAL 状态机、MCP 服务与 `baton promote-seed --dest <dir>`。 |
| [`v0.2.0`](https://github.com/KungerChen/VibeBaton/tree/v0.2.0) | 2026-11-21 | 用时 107 分钟自举完成节点图引擎（`3/3` 里程碑、`9/9` 任务，测试从 `6` 增至 `63` 项），零运行时依赖。 |
| [`v0.3.0`](https://github.com/KungerChen/VibeBaton/tree/v0.3.0) | 2026-11-21 | 代号 `canvas`：交付标准库 HTTP/SSE 服务与 React 19 Studio（`141` 前端 + `106` 后端 = `247` 项测试）。 |
| [`v0.9.0-beta`](https://github.com/KungerChen/VibeBaton/tree/v0.9.0-beta) | 2026-11-22 | 7 套配方广场预设、智能配给、启动门禁、实时画布联动、双语战报与 `benchmarks/` 对照工具。 |
| [`v1.0.0`](https://github.com/KungerChen/VibeBaton/tree/v1.0.0) | 2026-11-22 | 原生 HTTP 提供方、Token/USD 计费、自动冲突解决器、`sandbox init` 与 [`scripts/install.ps1`](scripts/install.ps1)。 |
| [`v1.0.1`](https://github.com/KungerChen/VibeBaton/tree/v1.0.1) | 2026-11-22 | 可调宽分栏、每秒刷新实时时钟、7 步聚光导览与 Mermaid/SVG 架构指引。 |
| [`v1.0.2`](https://github.com/KungerChen/VibeBaton/tree/v1.0.2) | 2026-11-22 | 通宵运行 Webhook/桌面通知与覆盖 6 种状态的 Studio `AttentionBanner`。 |
| [`v1.0.3`](https://github.com/KungerChen/VibeBaton/tree/v1.0.3) | 2026-11-22 | 三层 API 定价（`custom > official_cache > builtin`）、CLI JSON/JSONL 用量计费与统一 DSH 品牌。 |
| [`v1.0.4`](https://github.com/KungerChen/VibeBaton/tree/v1.0.4) | 2026-11-22 | `baton export-case`、四层脱敏 `.baton-case.json` 运行包与通用案例回放播放器。 |

完整记录见 [CHANGELOG.md](CHANGELOG.md)。双副本自举通过 `baton promote-seed --dest <dir>` 重建独立运行器快照。

</details>

## 自己回放，亲眼核验运行过程

- **配方（`.baton.json` / `#recipe=` 链接）** 仅分享工作流拓扑与角色路由，不含任何运行历史。
- **运行案例（`.baton-case.json`）** 导出可回放的图拓扑、事件轨迹、指标与脱敏审计报告。新克隆仓库内置**一期教程（`1 小时 48 分 · 9/9 任务`）**，零 API Key 即可直接回放（本地 Stage 4.8 SQLite 运行库已加入 `.gitignore`）。

<table><tr>
  <td width="50%"><img src="docs/assets/studio-replay-demo.gif" alt="16 FPS 案例回放动图，展示一期教程 60 倍速粒子接力、门禁打回返修与同步轨迹。" width="100%" /><br /><sub><strong>案例回放（16 FPS 实景动图）：</strong>一期教程实时驱动画布粒子接力、门禁返修与右侧同步轨迹。</sub></td>
  <td width="50%"><img src="docs/assets/run-telemetry.png" alt="运行遥测界面，展示 6 小时 33 分阶段计时、Token 计数与 34/49 次计价 CLI 调用合计 $22.50。" width="100%" /><br /><sub><strong>运行遥测：</strong>各阶段计时（<code>6h 33m</code>）、Token 明细，以及 <code>34/49</code> 次计价 CLI 调用折算的 <code>$22.50</code>。</sub></td>
</tr><tr>
  <td width="50%"><img src="docs/assets/studio-liquid-theme.gif" alt="16 FPS 液态流体换肤动图，展示三栏 VibeBaton Studio 工作台明暗主题波浪切换。" width="100%" /><br /><sub><strong>液态换肤与三栏工作台（16 FPS）：</strong>平滑无闪烁的流体换肤波浪与节点画布交互。</sub></td>
  <td width="50%"><img src="docs/assets/studio-dag-redaction.gif" alt="16 FPS 20 节点真实运行 DAG 与导出运行案例四层脱敏检查弹窗动图。" width="100%" /><br /><sub><strong>20 节点 DAG 与四层脱敏导出（16 FPS）：</strong>切换查看真实任务依赖图，分享前实时校验隐私脱敏。</sub></td>
</tr></table>

<details>
<summary>四层脱敏与运行案例导出预览</summary>

<p align="center"><img src="docs/assets/recipe-share.png" alt="导出运行案例弹窗，展示四层脱敏检查清单与 clean 状态。" width="62%" /></p>

使用 `baton export-case --repo . --run-id <id>` 导出（可用 `--no-reviews` 省略审校摘要，或 `--anonymize --out <file>` 匿名化运行 ID 与文件名）。四层模式规则依次清理：**（1）** 密钥与 API Key、**（2）** 本机路径与用户名、**（3）** 邮箱与私有 IPv4 地址、**（4）** 原始 diff 与报错堆栈。仅当 `redaction_report.clean == true` 时 CLI 与 Studio 才放行导出——该审计校验的是既定模式规则，而非保证任意自由文本绝无 PII。
</details>

## 快速开始

1. **安装** — 需要 Python 3.11+（`baton` CLI 与服务端保持 `dependencies = []`）及 Git；构建 Studio 前端需要 `Node 20+`：
   - **Windows**（[`scripts/install.ps1`](scripts/install.ps1)）：先执行 `.\scripts\install.ps1`，再激活 `.\.venv\Scripts\Activate.ps1` · **Linux / macOS**：`python -m pip install -e .`
   - **构建 Studio 前端**：`npm --prefix web ci && npm --prefix web run build`
2. **检查环境并启动 Studio（支持零密钥导览与独立桌面窗）** — 即使尚未配置 API Key，也可立刻运行 `baton ui`（或 `baton ui --app` 弹出无地址栏的独立桌面应用窗口，Windows 用户可直接双击 [`VibeBaton-Studio.bat`](VibeBaton-Studio.bat) 一键启动）。Studio 默认打开工作台。点顶栏的**工作流实验室**即可打开一期教程回放与离线模拟器。
   ```sh
   baton init --repo . && baton doctor --repo .
   baton ui --app
   ```
   *Windows 桌面快捷方式：* 运行一次 `.\scripts\launch-studio.ps1 -CreateShortcut` 即可在桌面生成带图标的 **VibeBaton Studio** 一键启动快捷方式。
3. **启动通宵运行与导出案例**（在已提交初始 commit 且配好模型提供方的目标 Git 仓库中执行）：
   ```sh
   baton run --repo . --rfc .baton/00_RFC.md --mode overnight --detach
   baton status && baton export-case --repo . --run-id <id>
   ```

> [!WARNING]
> **要在不可信仓库上运行？** 请先执行 `baton sandbox init --repo .` 生成容器脚手架并核对后再构建，详见 [docs/SECURITY.md](docs/SECURITY.md)。

<details>
<summary>容器沙箱（<code>baton sandbox init</code>）</summary>

`baton sandbox init --repo .` 会生成 Docker Compose 与 DevContainer 配置：仅挂载 `/workspace`（不挂载 `~/.ssh`）、丢弃全部 Linux capabilities、启用 `no-new-privileges`、以非 root 用户 `baton` 运行，并在 Compose 中启用只读根文件系统（`tmpfs` 挂载 `/tmp` 与缓存；DevContainer 未启用只读 rootfs）。归档包仅含 Python/CLI 资源，不包含 `web/dist` 与各提供方 CLI——执行 `docker compose -f sandbox/docker-compose.yml run --build --rm vibebaton sh` 前需在容器环境中配置可用提供方。
</details>
<details>
<summary>原生 HTTP 提供方（<code>type = "http"</code>）</summary>

OpenAI 兼容 `/v1/chat/completions` 提供方发起单轮调用，适合规划与文本审校（实际修改仓库文件的编码工人需使用 `claude`、`codex`、`dsh` 等编辑型 CLI）。在 `.baton/baton.toml` 中添加配置并设置 `$env:DEEPSEEK_API_KEY = "YOUR_DEEPSEEK_API_KEY"`：
```toml
[providers.deepseek_http]
type = "http"
base_url = "https://api.deepseek.com/v1"
api_key_env = "DEEPSEEK_API_KEY"
```
注：`baton doctor` 会直接校检 HTTP 端点与密钥配置（并支持 `--role` 实测）。`Retry-After` 按整数秒解析。
</details>
<details>
<summary>三层 API 定价（<code>baton pricing</code>）</summary>

费率按 `custom > official_cache > builtin` 优先级解析，官方价格缓存刷新窗口为 24 小时，同时汇总 CLI JSON/JSONL 与 HTTP 调用成本。可通过 `baton pricing sync --repo .` 与 `baton pricing show --repo .` 同步和查看。
</details>
<details>
<summary>通宵 Webhook 与桌面提醒（<code>baton notify-test</code>）</summary>

在 `.baton/baton.toml` 中配置 `[notifications]`，支持飞书、企业微信、钉钉、Slack、Discord、通用 Webhook、Windows 桌面通知与终端响铃。Studio 顶栏的**决策收件箱**列出需要关注的运行，**设置 → 通知**（`#/settings/notifications`）可在不暴露 Webhook 地址或密钥的前提下测试已配置通道。命令行下可使用 `baton notify-test --repo .` 测试投递（参见 [baton.example.toml](baton.example.toml)）。
</details>
<details>
<summary>Antigravity MCP 服务（<code>baton mcp</code>）</summary>

通过 `baton mcp --repo <path>` 或 `<repo>/src` 暴露全部 9 个 MCP 控制面工具（`baton_health`、`baton_start`、`baton_status`、`baton_logs`、`baton_resolve`、`baton_control`、`baton_final_package`、`baton_list_presets`、`baton_validate_graph`），配置见 [agy_integration/mcp_config.snippet.json](agy_integration/mcp_config.snippet.json) · [agy_integration/SKILL.md](agy_integration/SKILL.md)。
</details>

## 坦诚的使用与安全边界

- **自备密钥与账单：** 纯本地运行、零加价代理，费用由模型提供方按你的账号直接结算。`$22.50` / `51.48M` 指标来自单次 Stage 4.8 运行（`run-20261122-232618-fc2591`）中 `34/49` 次计价 CLI 调用；[`benchmarks/`](benchmarks/) 默认以 `--mock` 运行，传入 `--live` 可做真实模型对比。
- **守卫 ≠ 内核沙箱：** 路径白名单守卫在单轮 CLI 结束后通过 Git 工作树执行审计与回滚。宿主机流水线仅用于可信仓库；运行不可信仓库请使用 `baton sandbox init`（见[安全模型](docs/SECURITY.md)）。
- **测试明确最出彩：** 最适合有清晰构建、Lint 或测试命令支撑的跨文件改造；单文件小修用单聊更快。
- **人类始终掌舵：** 每次运行把完成的里程碑合入自己的 `baton/runs/<id>` 分支（停在 `READY_FOR_FINAL_GATE`），在人类操作者或 L0 架构师审阅合入前绝不触碰 `main`（`PLAN_AMENDMENT` 也会暂停进入 `WAITING_HUMAN`；`[policies].require_human_approval_at` 记录项目门禁策略）。

## 版本与文档

`v1.0.0` 带来了原生 HTTP 提供方、自动冲突解决器、容器沙箱脚手架与 Windows 安装器；随后的 `v1.0.1`–`v1.0.4` 陆续交付了可调宽分栏、通宵提醒、三层定价与脱敏案例回放。`v1.1.0` 加入专家会诊模式，`v1.2.0` 带来引导模式、通用 CLI 注册表与双语技术术语表，`v1.3.0` 进一步补齐 Studio 助手、签收页结构化 Diff 与逐行批注、未跑节点改模、实时输出与阻塞计数、`[worktree]` 通用预置、配额精准休眠与外网扫码移动工作台。  
[GitHub Releases](https://github.com/KungerChen/VibeBaton/releases) · [更新日志](CHANGELOG.md) · [v1.0 发布说明](docs/RELEASE_NOTES_v1.0.md) · [入门教程](docs/TUTORIAL.md) · [路线图](docs/ROADMAP.md) · [安全模型](docs/SECURITY.md)

## 参与贡献与许可证

```sh
python scripts/run_tests_parallel.py
npm --prefix web ci && npm --prefix web test
```

`scripts/run_tests_parallel.py` 把每个 `tests/test_*.py` 模块放进单独的进程并行跑（默认同时 14 个，Linux 约 4 分钟，Windows 下将 `git.exe` 列入 Defender 排除项后实测约 9 分钟，串行约 28 分钟）；失败的模块会单独重跑一次，重跑通过的记为 FLAKY；结尾输出与 unittest 相同的 `Ran N tests` 和 `OK`/`FAILED` 两行。仍可用 `python -m unittest discover -s tests -v` 串行运行。当宿主机缺少 Docker、Windows 符号链接权限或未跟踪的本地 SQLite 运行库时，Python 测试会按条件跳过对应检查。本项目基于 [MIT 许可证](LICENSE)开源。
