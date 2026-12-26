<div align="center">

[English](README.md) | **简体中文**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/hero-light.svg" />
  <img src="./docs/assets/hero-light.svg" alt="VibeBaton（baton）本地多模型 AI 编程编排器：RFC 契约、PlanDAG、工作树并发执行、机械门禁与 AI 评审、人工终审合入。" width="1280" />
</picture>

**VibeBaton（`baton`）是一个在本机运行的多模型 AI 编程编排器。**  
你写需求契约（RFC），VibeBaton 把它编译为依赖图（`PlanDAG`），让每个任务在各自的 Git 工作树里执行，先过路径白名单和确定性测试门禁，再送 AI 评审，最后由你确认才合入 `main`。

[![版本](https://img.shields.io/github/v/tag/KungerChen/VibeBaton?sort=semver&label=version&style=flat-square&color=2563eb)](https://github.com/KungerChen/VibeBaton/tags)
[![测试：8,891 项（3,985 UI + 4,906 Py）](https://img.shields.io/badge/tests-8%2C891%20%283%2C985%20UI%20%2B%204%2C906%20Py%29-0e7490?style=flat-square)](#版本演进与开发验证)
[![License](https://img.shields.io/github/license/KungerChen/VibeBaton?style=flat-square&color=6d28d9)](LICENSE)
[![Python 3.11+ 标准库核心](https://img.shields.io/badge/Python%203.11%2B-stdlib%20core-1d4ed8?style=flat-square)](pyproject.toml)
[![Windows · Linux · macOS · Docker](https://img.shields.io/badge/platform-Windows%20%C2%B7%20Linux%20%C2%B7%20macOS%20%C2%B7%20Docker-475569?style=flat-square)](#快速开始)

[快速开始](#快速开始) · [工作原理](#工作原理) · [Studio 工作台](#studio-工作台) · [配置与命令行](#配置与命令行参考) · [安全边界](#安全边界与适用范围) · [版本演进](#版本演进与开发验证)

</div>

## 快速开始

需要 **Python 3.11+**（核心零第三方运行时依赖，`dependencies = []`）、**Git**，以及从源码构建 Studio 前端所需的 **Node.js 20+**。

1. **安装 `baton` 并构建 Studio 前端**
   ```sh
   git clone https://github.com/KungerChen/VibeBaton.git
   cd VibeBaton
   ```
   - **Windows**（[`scripts/install.ps1`](scripts/install.ps1) 会创建 `.venv` 并安装进去）：
     ```powershell
     .\scripts\install.ps1
     .\.venv\Scripts\Activate.ps1
     ```
   - **Linux / macOS**：
     ```sh
     python -m pip install -e .
     ```
   - **前端产物**（生成 `web/dist`，各平台都需要）：
     ```sh
     npm --prefix web ci && npm --prefix web run build
     ```

2. **启动 Studio**（只监听 `127.0.0.1`）
   ```sh
   baton ui --app
   ```
   在顶部的就绪胶囊里选择项目文件夹、按需开启 Git，并扫描、安装或登录本机的 AI 编程 CLI。Windows 下也可以直接双击 [`VibeBaton-Studio.bat`](VibeBaton-Studio.bat)，或运行一次 `.\scripts\launch-studio.ps1 -CreateShortcut` 在桌面创建快捷方式。

   还没有密钥？从顶栏进入**工作流实验室**（`#/lab`），可以离线模拟 `happy_path`、`gate_retry` 与 `escalate`，或回放内置的运行案例。

3. **或者用命令行无人值守运行**（在你的项目里执行；它须是至少有一次提交的 Git 仓库）
   ```sh
   baton init --repo .      # 写入 .baton/ 配置和一份 RFC 模板
   baton doctor --repo .    # 检查 Git、Python 与本机的编程 CLI
   baton run --repo . --rfc .baton/00_RFC.md --mode overnight --detach
   baton status --repo .
   baton report --repo . --run-id <id>
   ```
   `baton run` 之前，先写好 `.baton/00_RFC.md`，并在 `.baton/baton.toml` 里配好模型提供方（参考 [baton.example.toml](baton.example.toml)）。

> [!NOTE]
> 运行第三方不可信仓库时，请先执行 `baton sandbox init --repo .` 生成容器隔离配置，详见 [docs/SECURITY.md](docs/SECURITY.md)。

## 工作原理

每次运行把 `.baton/00_RFC.md` 编译为里程碑与任务组成的 DAG。任务并发执行，各自独占一个 Git 工作树并受路径白名单约束。确定性的构建、Lint 和测试命令先跑，通过后才调用 AI 评审。完成的成果停在 `baton/runs/<id>` 分支，等你批准后才合入 `main`。

```mermaid
flowchart TB
    RFC["RFC 契约<br/>L0 · 你"] --> Plan["PlanDAG<br/>L1 规划师"]
    RFC -.-> Panel["00_PANEL · 可选会诊<br/>三位专家 + 综合者"] -.-> Plan
    Plan --> WT["每个任务一个 Git 工作树<br/>L2 / L3 执行者 · allowed_paths 白名单"]
    WT --> Gate{{"机械门禁<br/>verify_cmd · gate_commands"}}
    Gate -- "失败：自修、升档、重试" --> WT
    Gate -- 通过 --> Rev{{"AI 评审<br/>任务级 · 里程碑级"}}
    Rev -- "有阻断项：返修" --> WT
    Rev -- 通过 --> Run["squash 合入 baton/runs/id<br/>冲突时自动消解"]
    Run --> Sign{{"READY_FOR_FINAL_GATE<br/>人工验收"}}
    Sign -- 批准 --> Main["main"]
    Sign -. "要求修改：发起修订运行" .-> RFC
```

| 层级 | 角色 | 职责 |
| :--- | :--- | :--- |
| `L0` | 操作者（你）+ 宿主架构师 | 维护 RFC，最终批准合入。 |
| `L1` | 规划师与里程碑评审 | 编译 `PlanDAG`，审计每个里程碑的结果。 |
| `L2` | 核心实现与任务评审 | 开发关键模块，对单个任务做微审。 |
| `L3` | 并发执行者 | 并行实现常规模块与测试。 |

多个 Agent 共用一个仓库时常出的问题，以及 VibeBaton 的对应机制：

| 多 Agent 常见问题 | VibeBaton 的机制 |
| :--- | :--- |
| **并发改动互相覆盖** | 每个任务独占一个 `.baton/worktrees/task-*` 工作树。每回合结束后检查 `allowed_paths`，越界的改动自动还原。 |
| **代码还没通过构建，就消耗 AI 评审** | 开启 `machine_gate_before_ai_review` 后，先跑确定性的测试与 Lint 命令；退出码非零就打回返修，不调用 AI 评审。 |
| **限流（`429`）卡住运行，或花费失控** | 区分可恢复的窗口限流（`window_cooldown`）与额度耗尽（`billing_exhausted`）。没有可用备用模型时，休眠到解析出的 `reset_at` 再续跑（上限为 `policies.max_quota_sleep_sec`）。另可设置调用次数、工作分钟数与上报美元成本的硬上限。 |
| **并行分支合入时冲突** | squash 合并在隔离的 `_merge_*` 工作树里进行。出现冲突时调用 Auto-Conflict-Resolver 消解，并在提交前重跑机械门禁。 |
| **看不清运行在做什么、花了多少** | 实时推送可读的 CLI 调用日志（`live-output`），经 SSE 推送结构化状态，运行可导出为四层脱敏的 `.baton-case.json`，费用按各提供方的 CLI JSON/JSONL 用量和三层 HTTP 美元定价统计。 |

## Studio 工作台

<img src="docs/assets/studio-overview.png" alt="VibeBaton Studio 施工界面：左侧蓝图、施工、验收三个阶段，中间任务图上两个任务正在运行，右侧是任务详情与实时输出。" width="100%" />

<p align="center"><em>施工页（<code>#/run/&lt;id&gt;/build</code>）：铜色表示已交出的阶段与连线，蓝色表示正在运行，虚线表示还没轮到。右侧是任务详情、交接关系与实时输出。截图使用演示数据，未调用任何模型。</em></p>

### 引导模式（`1 蓝图` · `2 施工` · `3 验收`）

**1 · 蓝图**（`#/blueprint`）：把想法变成可以发车的规范。

- 通过对话起草需求，或直接粘贴已有的 RFC。
- 选择已有项目，或用**新建项目**创建一个带 Git 和默认配置的空项目。
- 通过**通用 CLI 注册表**检查仓库与凭据是否就绪（覆盖 **9 种 CLI 驱动**：`claude`、`codex`、`dsh`、`gemini`、`opencode`、`aider`、`qwen`、`copilot`、`agy`）。
- 第一次使用时先确认推荐阵容。推荐随模型目录更新；同一产品线出了新型号，发车时会提醒，不会自动更换已保存的配置。在**设置 → 工作流**里改过的角色，发车时用你选的模型；点「恢复默认」就重新跟着推荐走。
- 可先做一次只读的三视角 `00_PANEL` 专家会诊（`baton run --mode panel`，产出 `master_spec.md` 与 `trace.json`）。
- 在 6 格「领域 × 级别」的**任务分工**表里指定模型，并把 RFC 验收条件绑定到验证命令。
- 可在规划完成后暂停（`pause_after_plan`），查看或改派各节点的模型后再开跑。
- 发车前核对阵容、上限和**施工起点**：从哪个分支的哪个提交开始，哪些提交和未提交改动不包含在内。

**2 · 施工**（`#/run/<id>/build`）：跟踪运行并随时干预。

- 点击任务、里程碑或交接连线，查看提示词、改动文件与回执。
- 在抽屉和**终端**底坞里实时跟随脱敏后的 CLI 输出。
- 为未开始或冷却中的任务、里程碑改派模型，并监控运行硬上限。
- 在**决策收件箱**逐件处理待决事项，每项都标出它阻塞了多少个下游任务（`decision_blocking`）。**离开期间**简报也在这里，由服务端根据你上次会话游标之后的事件确定性汇总。
- 运行失败或停下时，从**修复并继续**恢复；不再需要的运行可以归档。

**3 · 验收**（`#/run/<id>/signoff`）：审阅结果，决定是否合入。

- 页面按**结论 → 证据 → 变更**排列，先看判断，再看依据。
- 对照 RFC 验收条件与门禁回执，逐条核对**证据矩阵**。无人值守的运行还会列出**中途发生了什么**。
- 在按五级风险排序的**代码变更**（Diff）审阅器里核对差异；多行批注会原样传入修订运行，没保存的批注可以恢复。
- 在后台批准合并，并实时查看门禁进度。
- 使用**谱系时间机器**：`revert_revision`、`abandon_all`，以及合并后的 `undo`——只要批准的那次合并仍是基准分支的最新提交，就恢复到批准前记录的基准提交。`baton-backup/<run_id>` 标签始终保留，可用于手动恢复。

<table><tr>
  <td width="72%" valign="top"><img src="docs/assets/studio-signoff.png" alt="VibeBaton 桌面端验收页：结论一节列出已完成和仍需核对的事项、任务数、改动文件、费用与人工介入次数，底部是要求修改和批准合并按钮。" width="100%" /><br /><sub><strong>桌面端验收页：</strong>先看结论，再往下是证据与代码变更；批准按钮固定在底部，并写明将合入多少个文件。</sub></td>
  <td width="28%" valign="top"><img src="docs/assets/studio-mobile.png" alt="VibeBaton 手机端工作台：运行状态、目标分支与候选提交，以及逐条门禁结果。" width="100%" /><br /><sub><strong>手机端工作台（&lt; 640px）：</strong>单列显示进度、合入目标、候选提交与门禁结果。</sub></td>
</tr></table>

### 无人值守与整期上限

打开**无人值守**后，正常情况下只需确认两次：发车前和合入前。中途遇到临时故障时，引擎在已授权的范围内自动重试，必要时把相关测试加入修改范围，或延长已超时的门禁。涉及改目标、花钱或扩大授权的，仍会停下来等你。

- **本期上限**：调用次数、模型时长、已报费用和返工次数各有提醒线和停车线。推荐值来自本项目的历史运行；项目第一次运行只提醒，不停车。到达停车线后不会自动恢复。
- **默认值**：用**新建项目**创建的项目默认打开，已有项目保持原样。可在**设置 → 工作流**修改，也可在发车时单独调整。

### 评审职责分离与费用锁

- **评审职责分离**（`[policies] review_separation`）：`default` 要求里程碑评审模型与最后写入并合并代码的模型不同；`strict` 排除范围内写过代码的全部模型；`relaxed` 不限制。发车和改派模型时先检查，引擎执行时再过滤。规则需要两个不同的评审模型和一个执行模型都已就绪，不够时不生效，从命令行或 MCP 发车会说明原因。确实没有可用模型时，运行停下等你：换一个评审模型、单次豁免、重做或中止，在 Studio、手机上或用 `baton resolve`（`--decision reassign_reviewer --review-model provider:model`）都能答复。单次豁免会记进战报。
- **仅用已确认套餐**（`[policies] subscription_only`）：本次运行只用已确认有套餐的服务商，额度用尽或限流时也不会切换到按量计费的 API。

### 故障恢复与配额调度

- **修复并继续**：失败或停下的运行统一从这里恢复。先说明停在哪里、保住了什么和下一步，确认后由服务端执行一次，只重做受影响的部分。换模型、人工接手等在「进阶操作」里。

- **[自动升级与专精修复](docs/RFC_STUDIO_WORKBENCH_P32.md)** 会保留跨轮未解决的问题，限制修复可改的文件，并对修复后的提交重新审核。发车时可以允许同一模型在本次返修中提高推理强度，默认关闭。已获授权的专家接管和备用模型仍然可用。
- **只读失败诊断**：运行失败时，在一次性的隔离检出中完成诊断（优先换用与刚失败者不同的就绪模型），可在宽弹窗里只读追问，并给出一个明确的下一步：普通重试、带说明重试、扩大 `allowed_paths` 或延长门禁超时。重试时还可以单次换用别的模型（`retry_model`）。
- **人工接手工作树（`takeover-<里程碑>`）**：运行在规划之后失败时，VibeBaton 检出失败里程碑的分支，你在本地修改并 `git commit`，再点击**交还并继续**。有未提交的改动时以 `409 WORKTREE_DIRTY` 拦住，避免丢失。
- **配额与环境问题处理**：
  - 发车前与运行中的登录态检查会在已配置的提供方之间回落；都不可用时停在 `WAITING_HUMAN`，不消耗任务重试次数。
  - 遇到窗口限流（`window_cooldown`）且没有可用备用时，休眠到 `reset_at` 自动续跑（上限为 `policies.max_quota_sleep_sec`）；你给该节点改派模型会立即唤醒。限流时间更长的，运行停下等你，并写明是哪些模型；限流过后批准，就接着往下做。
  - 额度耗尽（`billing_exhausted`）直接转人工处理。
  - 门禁命令启动不了时，在证据矩阵里单独记为 `environment_error`，不算测试失败。

### 审批策略

审批策略决定运行多久停下来问你一次：`step_by_step`、`smart_guard`、`final_gate_only`，或自定义关卡。项目默认值在**设置 → 工作流**（`#/settings/workflow`）里设定，可在**蓝图**为单次运行覆盖，也可在**施工**中途切换。符合条件的决策可以一次授权到本次运行结束，覆盖之后的同类决策。合入 `main` 始终需要人工明确批准；里程碑推迟的范围项，会关联到后续收尾里程碑的门禁回执。

### 远程扫码配对与手机端工作台

1. 在**设置 → 远程控制**（`#/settings/remote`）开启。
2. 用 `baton ui --host 0.0.0.0` 让 Studio 监听非回环地址，或经 HTTPS 反向代理 / Tailscale 转发到 `127.0.0.1`。
3. 用手机扫描二维码（纯标准库生成的内联 SVG），输入 12 位一次性配对码。

- **认证**：远程访问关闭时，本机免登录，其他设备一律拒绝。开启后，本机也凭桌面会话访问：打开开关的浏览器直接获得，其他窗口用 `baton open` 打开。远程客户端用一次性配对码换取 `HttpOnly; SameSite=Strict` 会话 Cookie；服务端只保存它的 SHA-256 摘要，并按 IP 限流防爆破。
- **传输**：默认放行 HTTPS 隧道与 Tailscale（`100.64.0.0/10`、`.ts.net`）。局域网明文 HTTP 须在桌面端显式勾选风险后才可用。
- **权限**：凭据、CLI 安装与登录、工作区切换只能在本机桌面操作（`LOCAL_DESKTOP_ONLY`）。远程批准合入与回退（`REMOTE_FINALIZE_DISABLED`）、远程发起施工（`REMOTE_LAUNCH_DISABLED`）默认关闭，须在桌面端开启。规范里的验收命令会在这台电脑上运行，所以发起施工另设开关；修改要求里的文字不会当成命令执行。
- **布局**：视口窄于 `640px` 时切换为单列四卡片的手机端视图。

### Studio 助手、双语术语表与实验室

- **Studio 助手（`Ctrl+/`）**：从顶栏打开，面板可以拖到任意位置。它基于工作区记录回答项目与运行的问题，可走已验证的 HTTP 端点或只读命令行。它能提议 15 项白名单操作，每项都要经过服务端生成的确认卡，并受工作区与引擎状态边界约束，包括处理待决事项和执行「修复并继续」。信息不够时会列出选项反问。它还可以为停下的运行整理人工接手交接单，梳理项目约定并带入蓝图，或对签收页的代码给出批注建议。对话变长后可以手动或自动压缩。工具栏里的额度面板显示订阅类 CLI 的 5 小时与每周额度，读不到时显示本地用量。项目记忆和脱敏后的聊天导出保存在 `<repo>/.baton/assistant/`（`memory.json`、`logs/*.jsonl`，已加入 `.gitignore`）；助手人设按设备保存在本机。
- **双语术语表、术语透镜与命令面板**：内置 220+ 条中英双语的工程与 VibeBaton **术语**，可在**术语表**抽屉或 **Ctrl+K** 命令面板里检索，并可用 **Alt+T** 开关行内**术语透镜**高亮。Studio 的地址路由统一声明在 `src/vibebaton/studio_locations.py`。
- **设置（`#/settings`）**：九页，依次为常规、外观、配置、助手、个性化、工作流、通知、远程控制、系统，可以搜索设置项。数据目录、启动时打开的项目、字体、自定义指令和回复风格都在这里修改。角色的主用和备用模型可以拖动调换顺序，助手用量可以按任意日期范围查看，模型单价可以排序和修改。
- **工作流实验室（`#/lab`）**：预览 8 套内置预设，离线校验自定义节点拓扑，导出和导入 `#recipe=` 分享链接，并用**案例回放播放器**播放脱敏的 `.baton-case.json`（由 `baton export-case` 导出）。

<details>
<summary>早期录屏（<code>v1.0.4</code> 界面）：案例回放、液态换肤与四层脱敏导出</summary>

以下动图录制于 `v1.0.4` 的工作流实验室界面；功能仍在，周边布局此后有调整。

<table><tr>
  <td width="33%"><img src="docs/assets/studio-replay-demo.gif" alt="16 FPS 案例回放动图，展示一期教程 60 倍速粒子接力、门禁返修与同步轨迹。" width="100%" /><br /><sub><strong>案例回放（16 FPS）：</strong><code>.baton-case.json</code> 回放与门禁打回演示。</sub></td>
  <td width="33%"><img src="docs/assets/studio-liquid-theme.gif" alt="16 FPS 液态流体换肤动图，展示工作台明暗主题波浪过渡。" width="100%" /><br /><sub><strong>液态换肤（16 FPS）：</strong>明暗主题双层平滑过渡。</sub></td>
  <td width="33%"><img src="docs/assets/studio-dag-redaction.gif" alt="16 FPS 导出运行案例四层脱敏检查弹窗动图。" width="100%" /><br /><sub><strong>四层脱敏导出（16 FPS）：</strong>自动清洗密钥、路径、邮箱/内网 IP 与原始 diff/堆栈。</sub></td>
</tr></table>

</details>

## 配置与命令行参考

<details>
<summary>通用工作树预置（<code>[worktree]</code>）</summary>

把体积大的依赖目录（如 `web/node_modules`）通过目录联接或符号链接共享给每个任务工作树，并把未纳入版本管理的配置模板（如 `.env`）复制进去。在 `.baton/baton.toml` 或**设置 → 工作流**里维护：
```toml
[worktree]
shared_dirs = ["web/node_modules"]
copy_files = [".env"]
```
任务没有改动过的复制文件，会在任务提交前自动清理。任务运行时 `PYTHONPATH` 优先指向任务工作树的 `src/`，排在宿主 `.venv` 的可编辑安装之前。

</details>
<details>
<summary>HTTP 与 CLI 模型提供方（OpenAI 兼容、Anthropic 原生接口与快速档）</summary>

在 `.baton/baton.toml` 里配置 OpenAI 兼容的 `/v1/chat/completions` 接口，或 `api.anthropic.com` 的 Anthropic 原生 `/v1/messages` 接口（支持 `output_config.effort`、`x-api-key`、OAuth `Bearer` 与流式 SSE）：
```toml
[providers.deepseek_http]
type = "http"
base_url = "https://api.deepseek.com/v1"
api_key_env = "DEEPSEEK_API_KEY"
```
只有 DeepSeek 官方密钥时，可以用 `dsh_deepseek`（通过 DeepSeek Harness 调用）；批量任务默认使用 `opencode_cli`。两者的配置都在 [baton.example.toml](baton.example.toml) 里。

命令模板包含 `{speed}` 占位符的 CLI（见 [baton.example.toml](baton.example.toml) 中的 Codex 配置）可在界面开启**快速**档（`model@effort+fast`）。

</details>
<details>
<summary>三层定价、通宵通知、容器沙箱与 Antigravity MCP</summary>

- **三层 API 定价**：按 `custom > official_cache > builtin` 的顺序解析费率（`baton pricing sync --repo .`、`baton pricing show --repo .`），汇总 CLI JSON/JSONL 与 HTTP 的用量费用。
- **通知通道**：在 `.baton/baton.toml` 配置 `[notifications]`，支持飞书、企业微信、钉钉、Slack、Discord、通用 Webhook、Windows 桌面弹窗与终端响铃（`baton notify-test --repo .`）。失败通知等自动诊断结束后再发，并附上处置建议。**免打扰**时段内只压下不急的通知，待决策和需要处理的失败照常发送。
- **容器沙箱**：`baton sandbox init --repo .` 生成 Compose 与 DevContainer 配置（`sandbox/docker-compose.yml`），只挂载 `/workspace`、丢弃 Linux capabilities、启用 `no-new-privileges` 并以非 root 用户运行。
- **MCP 服务**：`baton mcp --repo <path>` 提供 9 个工具（`baton_health`、`baton_start`、`baton_status`、`baton_logs`、`baton_resolve`、`baton_control`、`baton_final_package`、`baton_list_presets`、`baton_validate_graph`），配置模板见 [agy_integration/mcp_config.snippet.json](agy_integration/mcp_config.snippet.json)。

</details>
<details>
<summary>上述功能用到的 Studio HTTP 接口</summary>

| 接口 | 用途 |
| :--- | :--- |
| `GET/PUT /api/scene-mode` | 读取或保存 6 格「领域 × 级别」任务分工表。 |
| `GET /api/runs/{id}/live-output` | 推送运行中任务或里程碑的脱敏 CLI 输出。 |
| `GET/PUT /api/runs/{id}/node-models` | 读取或改派节点模型（限未开始或冷却中的节点）。 |
| `GET /api/inbox-briefing` | 决策收件箱与**离开期间**简报，根据会话游标之后的事件汇总。 |
| `GET/POST /api/runs/{id}/recovery` | 读取恢复方案，或按方案执行一次「修复并继续」。 |
| `PUT /api/config/unattended` · `PUT /api/config/review-separation` | 保存无人值守与评审职责分离的项目默认值。 |
| `GET /api/workspace/launch-base` | 发车起点，以及不包含的未提交改动数。 |
| `GET /api/runs/{id}/diff` | 验收页按风险排序的差异。 |
| `GET /api/runs/{id}/approval` | 后台批准合并的进度（以 `background: true` 发起，返回 `202`）。 |
| `POST /api/runs/{id}/retry` | 重试失败的运行，可带单次 `retry_model`。 |
| `GET/POST /api/runs/{id}/handoff` | 查看并交还接手工作树（有未提交改动时返回 `409 WORKTREE_DIRTY`）。 |
| `GET/PUT /api/workspace/worktree-presets` | 读取或保存 `[worktree]` 预置。 |

</details>

## 安全边界与适用范围

- **直连账号与计费**：CLI 与 HTTP 端点直接使用你本机的账号与密钥，中间没有第三方代理。Studio 在配置快照与接口响应里掩码凭据值。
- **路径守卫不是沙箱**：工作树路径守卫在每回合结束后审计改动、还原越界部分，并不在内核层面限制宿主进程。宿主机直接运行只适用于可信仓库；不可信代码请先用 `baton sandbox init` 建容器沙箱。
- **典型适用场景**：有明确构建、Lint 或测试命令的项目里的跨文件功能开发、重构与测试补齐。
- **主分支边界**：运行把各里程碑合入 `baton/runs/<id>`（`READY_FOR_FINAL_GATE`），只有在你明确批准后才改动 `main`。未记录 `start_sha` 的历史运行继续使用 `[daemon] dev_branch`。

## 版本演进与开发验证

**`v0.2.0` 至 `v1.2.0`** 以及 Studio Workbench 第 1–23 期，都是 VibeBaton 在自身仓库上自举完成的。第 24–29 期改由宿主架构师统筹施工；**`v1.3.0`** 一并发布第 1–29 期的成果。自举仍作为产品功能保留（`baton promote-seed --dest <dir>`）。**`v1.4.0`** 的内容多数又由自举运行完成；**`v1.4.1`** 修的是发布后全项目自查发现的问题。明细见[更新日志](CHANGELOG.md)。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/timeline-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/timeline-light.svg" />
  <img src="./docs/assets/timeline-light.svg" alt="2026 年 11 月 21 日至 12 月 25 日 14 个版本标签演进时间线，从 v0.1-seed 标准库核心至 v1.4.1 无人值守与统一恢复。" width="1280" />
</picture>

<details>
<summary>全部 14 个版本标签（<code>v0.1-seed</code> → <code>v1.4.1</code>）</summary>

| 版本标签 | 日期 | 核心交付 |
| :--- | :--- | :--- |
| [`v0.1-seed`](https://github.com/KungerChen/VibeBaton/tree/v0.1-seed) | 2026-11-21 | 零依赖 Python 3.11+ 标准库核心、SQLite WAL 状态机、MCP 服务与 `baton promote-seed`。 |
| [`v0.2.0`](https://github.com/KungerChen/VibeBaton/tree/v0.2.0) | 2026-11-21 | 107 分钟自举产出节点图引擎（`graph_schema.py`、`graph_engine.py`、4 套预设；`3/3` 里程碑、`9/9` 任务、`63` 项测试）。 |
| [`v0.3.0`](https://github.com/KungerChen/VibeBaton/tree/v0.3.0) | 2026-11-21 | 标准库 HTTP/SSE 服务与 React 19 Studio（`141` 前端 + `106` Python = `247` 项测试）。 |
| [`v0.9.0-beta`](https://github.com/KungerChen/VibeBaton/tree/v0.9.0-beta) | 2026-11-22 | 配方广场、智能配给、发车预检、实时画布同步、双语战报与 `benchmarks/` 对照集。 |
| [`v1.0.0`](https://github.com/KungerChen/VibeBaton/tree/v1.0.0) | 2026-11-22 | 原生 HTTP 提供方、Token/USD 账单、自动冲突消解、`sandbox init` 与 [`scripts/install.ps1`](scripts/install.ps1)。 |
| [`v1.0.1`](https://github.com/KungerChen/VibeBaton/tree/v1.0.1) | 2026-11-22 | 可调宽分栏、每秒刷新的实时时钟、7 步聚光导览与架构图示。 |
| [`v1.0.2`](https://github.com/KungerChen/VibeBaton/tree/v1.0.2) | 2026-11-22 | 通宵运行 Webhook/桌面通知与覆盖 6 种状态的 Studio `AttentionBanner`。 |
| [`v1.0.3`](https://github.com/KungerChen/VibeBaton/tree/v1.0.3) | 2026-11-22 | 三层定价引擎（`custom > official_cache > builtin`）、CLI JSON/JSONL 用量采集与 DSH 命名统一。 |
| [`v1.0.4`](https://github.com/KungerChen/VibeBaton/tree/v1.0.4) | 2026-11-23 | `baton export-case`、四层脱敏 `.baton-case.json` 导出与通用案例回放播放器。 |
| [`v1.1.0`](https://github.com/KungerChen/VibeBaton/tree/v1.1.0) | 2026-11-24 | 多专家并发会诊 `00_PANEL` 模式、确定性 `trace.json` 溯源与 `specialist_panel` 预设。 |
| [`v1.2.0`](https://github.com/KungerChen/VibeBaton/tree/v1.2.0) | 2026-11-24 | 引导模式工作台、通用 CLI 注册表与 220+ 条双语技术术语表。 |
| [`v1.3.0`](https://github.com/KungerChen/VibeBaton/tree/v1.3.0) | 2026-12-12 | Studio Workbench 第 1–29 期：助手、风险排序 Diff 与批注、节点改派模型、实时输出与阻塞计数、`[worktree]` 预置、配额休眠到重置时刻、外网扫码与手机端签收。 |
| [`v1.4.0`](https://github.com/KungerChen/VibeBaton/tree/v1.4.0) | 2026-12-23 | 无人值守与整期上限、「修复并继续」统一恢复、评审职责分离与套餐锁、随目录更新的推荐阵容、九页设置与三段式验收页。 |
| [`v1.4.1`](https://github.com/KungerChen/VibeBaton/tree/v1.4.1) | 2026-12-25 | 修好构建忽略产物报错与运行卡住的几种情形，评审职责分离在各个发车入口都生效，设置里的模型真正用于发车，费用记全，手机发起施工另设开关。 |

</details>

### 运行测试

```sh
python -I -B -X utf8 scripts/run_wsl_regression.py --standalone
npm --prefix web ci && npm --prefix web test
```

第一条命令对已提交的 `HEAD` 跑 Python 全量。Windows 上优先使用 WSL2（约 3 分钟），不可用时改为本机并行（把 `git.exe` 加入 Defender 排除项后约 9 分钟）；Linux 上约 4 分钟。平时改代码只跑相关模块，例如 `python scripts/run_tests_parallel.py test_gates`。并行负载下失败的模块会自动单独重跑，重跑通过则记为 flaky。

[版本标签](https://github.com/KungerChen/VibeBaton/tags) · [GitHub Releases](https://github.com/KungerChen/VibeBaton/releases) · [更新日志](CHANGELOG.md) · [v1.0 发布说明](docs/RELEASE_NOTES_v1.0.md) · [入门教程](docs/TUTORIAL.md) · [路线图](docs/ROADMAP.md) · [安全模型](docs/SECURITY.md) · [MIT 许可证](LICENSE)
