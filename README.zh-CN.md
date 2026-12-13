<div align="center">

[English](README.md) | **简体中文**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/hero-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/hero-light.svg" />
  <img src="./docs/assets/hero-light.svg" alt="VibeBaton（baton）本地多模型 AI 编程编排器：RFC 契约、PlanDAG、工作树并发执行、机械门禁与 AI 审校、人工终审合入。" width="1280" />
</picture>

**VibeBaton（`baton`）是一个面向本地代码仓库的多模型 AI 编程编排器。**  
将需求契约（RFC）编译为依赖图（`PlanDAG`），在隔离 Git 工作树中并发执行任务，经路径白名单与确定性测试门禁把关后再送 AI 审校，最终由人工确认合入 `main`。

[![Release](https://img.shields.io/github/v/release/KungerChen/VibeBaton?display_name=tag&style=flat-square&color=2563eb)](https://github.com/KungerChen/VibeBaton/releases)
[![测试：5,868 项（2,792 UI + 3,076 Py）](https://img.shields.io/badge/tests-5%2C868%20%282%2C792%20UI%20%2B%203%2C076%20Py%29-0e7490?style=flat-square)](#版本演进与开发验证)
[![License](https://img.shields.io/github/license/KungerChen/VibeBaton?style=flat-square&color=6d28d9)](LICENSE)
[![Python 3.11+ 标准库核心](https://img.shields.io/badge/Python%203.11%2B-stdlib%20core-1d4ed8?style=flat-square)](pyproject.toml)
[![Windows · Linux · macOS · Docker](https://img.shields.io/badge/platform-Windows%20%C2%B7%20Linux%20%C2%B7%20macOS%20%C2%B7%20Docker-475569?style=flat-square)](#快速开始)

[快速开始](#快速开始) · [架构与执行闭环](#架构与执行闭环) · [Studio 工作台](#studio-工作台) · [配置与命令行](#配置与命令行参考) · [安全边界](#安全边界与适用范围)

</div>

## 快速开始

需要 **Python 3.11+**（核心零第三方运行时依赖 `dependencies = []`）、**Git**，以及构建前端界面所需的 **Node.js 20+**。

1. **安装 `baton` 与构建前端产物**
   - **Windows**（[`scripts/install.ps1`](scripts/install.ps1)）：
     ```powershell
     .\scripts\install.ps1
     .\.venv\Scripts\Activate.ps1
     ```
   - **Linux / macOS**：
     ```sh
     python -m pip install -e .
     ```
   - **构建 Studio 前端**（生成 `web/dist`）：
     ```sh
     npm --prefix web ci && npm --prefix web run build
     ```

2. **初始化仓库并启动 Studio（默认监听 `127.0.0.1`）**
   ```sh
   baton init --repo . && baton doctor --repo .
   baton ui --app
   ```
   Windows 下可直接双击 [`VibeBaton-Studio.bat`](VibeBaton-Studio.bat)，或运行一次 `.\scripts\launch-studio.ps1 -CreateShortcut` 在桌面固定图标。零密钥状态下可通过顶栏**工作流实验室**（`#/lab`）离线模拟 `happy_path`、`gate_retry` 与 `escalate`，或直接回放内置运行案例。

3. **发起后台无人值守运行**（在已提交初始 commit 并配好提供方的仓库中）
   ```sh
   baton run --repo . --rfc .baton/00_RFC.md --mode overnight --detach
   baton status && baton report --repo . --run-id <id>
   ```

> [!NOTE]
> 运行第三方不可信仓库时，请先执行 `baton sandbox init --repo .` 生成容器隔离配置，详见 [docs/SECURITY.md](docs/SECURITY.md)。

## 架构与执行闭环

每次运行把 `.baton/00_RFC.md` 编译为里程碑与任务 DAG，在独立 Git 工作树中并发实施并经由路径白名单与测试门禁校验，所有里程碑成果停留在 `baton/runs/<id>` 分支，等待人类验收后合入 `main`。

```mermaid
flowchart LR
    L0["L0 人类 · RFC 契约"] --> P{"可选 00_PANEL<br/>(三专家并发 + 综合者)"}
    P --> L1["L1 规划师 · PlanDAG"]
    L1 --> WT["隔离任务工作树<br/>(allowed_paths 白名单守卫)"]
    WT --> Gate["确定性机械门禁<br/>(verify_cmd 与 gate_commands)"]
    Gate -->|失败| Repair["自修 / 阶梯升档 / 重试"]
    Repair -.-> WT
    Gate -->|通过| Rev["逐任务与里程碑审校<br/>(仅阻断项触发返修)"]
    Rev -->|通过| Merge["压扁合入 baton/runs/id<br/>(碰撞时自动消解冲突)"]
    Merge --> SignOff["停在 READY_FOR_FINAL_GATE<br/>人工签收合入 main"]
```

- **四层职责分工**：`L0`（操作者 + 宿主架构师）维护 RFC 并最终批准合入；`L1` 编译 `PlanDAG` 并审计里程碑；`L2` 承接关键模块开发与单任务微审；`L3` 并发实现常规业务模块与单元测试。

| 多 Agent 常见问题 | VibeBaton 工程机制 |
| :--- | :--- |
| **并发改动互相覆盖** | 每项任务独占 `.baton/worktrees/task-*` 工作树，回合结束后校验 `allowed_paths` 并自动还原越权变更。 |
| **跳过测试直接交付** | 开启 `machine_gate_before_ai_review` 后，必须先通过构建与测试门禁，才会派发 AI 审校。 |
| **限流（`429`）与花费失控** | 区分可恢复窗口冷却（`window_cooldown`，解析 `reset_at` 并在 `policies.max_quota_sleep_sec` 内精准休眠续跑）与硬欠费（`billing_exhausted`），配合调用次数、工作分钟与上报美元上限。 |
| **并行合入冲突** | 在 `_merge_*` 隔离工作树执行 squash 合并，冲突时调度 Auto-Conflict-Resolver 消解分歧并重跑门禁。 |
| **执行过程与开销不透明** | 实时输出流（`live-output`）、SSE 状态推流、四层脱敏 `.baton-case.json` 导出，以及 CLI JSON/JSONL 与三层 HTTP 美元计价。 |

## Studio 工作台

<img src="docs/assets/studio-overview.png" alt="VibeBaton v1.3.0 Studio 施工界面，展示蓝图/施工/验收导航、实时 PlanDAG 图、绿色就绪胶囊与右侧实时输出抽屉。" width="100%" />

<p align="center"><em><code>v1.3.0</code> 施工页（<code>#/run/&lt;id&gt;/build</code>）：三阶段导航、顶栏就绪胶囊、实时任务 DAG、右侧流式输出抽屉与底栏时间线摘要。</em></p>

### 引导模式（`1 蓝图` · `2 施工` · `3 验收`）

- **蓝图（`#/blueprint`）**：支持交互对话起草或直接粘贴 RFC；通过**通用 CLI 注册表**扫描本机工具就绪状态（覆盖 **9 种 CLI 驱动**：`claude`、`codex`、`dsh`、`gemini`、`opencode`、`aider`、`qwen`、`copilot`、`agy`）；按需开启三视角并发 `00_PANEL` 专家会诊（`baton run --mode panel`，产出 `master_spec.md` 与 `trace.json`）；配置 6 格领域 × 级别**任务分工**（`GET/PUT /api/scene-mode`）与验收条件门禁绑定，并支持 `pause_after_plan` 规划后暂停调图再开跑。
- **施工（`#/run/<id>/build`）**：点击节点或连线查看提示词、改动文件与回执；运行中的任务/里程碑抽屉与**终端**底坞实时跟随 CLI 输出（`GET /api/runs/{id}/live-output`）；支持为未开始或冷却中的节点单点改派模型（`GET/PUT /api/runs/{id}/node-models`）；在**决策收件箱**查看阻塞下游任务数（`decision_blocking`）及服务端确定性汇总的**离开期间**隔夜晨报（`GET /api/briefing`）。
- **验收（`#/run/<id>/signoff`）**：在五级风险排序的**代码变更（Diff）**审阅器（`GET /api/runs/{id}/diff`）中核对差异与多行批注（原样直传修订运行），逐条比对**证据矩阵**与机械门禁回执，支持不阻塞服务的**后台批准**（`background: true`，返回 `202` 与实时门禁日志 `GET /api/runs/{id}/approval`），并提供**谱系时间机器**（`revert_revision`、`abandon_all` 及合并后 `undo`——当批准合并仍为基准分支最新提交时，恢复至批准前记录的基准提交，同时保留 `baton-backup/<run_id>` 恢复标签）。

<table><tr>
  <td width="72%" valign="top"><img src="docs/assets/studio-signoff.png" alt="VibeBaton v1.3.0 桌面端验收页，展示按风险排序的代码变更 Diff、归属任务标签、门禁汇总与批准合并按钮。" width="100%" /><br /><sub><strong>桌面端验收页：</strong>风险排序 Diff 审阅器、任务归属标注、门禁回执汇总与终审合入控制。</sub></td>
  <td width="28%" valign="top"><img src="docs/assets/studio-mobile.png" alt="VibeBaton v1.3.0 小于 640px 单列手机端工作台，展示实时输出尾行、时间线事件、门禁通过标签与展开的代码 Diff。" width="100%" /><br /><sub><strong>手机端工作台（&lt; 640px）：</strong>单列呈现进度尾行、门禁状态徽章与可展开单列 Diff。</sub></td>
</tr></table>

### 故障恢复与配额调度

- **只读失败诊断**：运行失败时在一次性隔离检出中完成诊断（优先切换不同于刚失败者的模型），支持宽弹窗只读追问，按结论给出唯一主操作（普通重试、带说明重试、扩大 `allowed_paths` 或延长门禁超时；`POST /api/runs/{id}/retry` 同时支持单次 `retry_model`）。
- **人工接手工作树（`takeover-<里程碑>`）**：规划后失败自动检出接手分支，本地修改并 `git commit` 后在 Studio 点击**交还并继续**（`GET/POST /api/runs/{id}/handoff`，未提交草稿触发 `409 WORKTREE_DIRTY` 保护）。
- **配额休眠与环境报错隔离**：触发限流时优先切换可用备用或回落配置；无备用时，窗口限流（`window_cooldown`）可在 `policies.max_quota_sleep_sec` 上限内休眠至 `reset_at` 自动续跑（单点改模立即唤醒），额度耗尽（`billing_exhausted`）直转人工处理；门禁进程启动失败独立记为 `environment_error`。

### 审批策略

在**设置 → 项目配置**（`#/settings/project`）选用 **Step by step**、**Smart guard**、**Final gate only** 或自定义关卡，可在**蓝图**单次发车覆盖并在**施工**中途热切换。除合入 `main` 固定保留人工终审外，其余同类放行支持本运行内授权豁免，范围推迟项在后续里程碑门禁通过后关联销账。

### 远程扫码配对与手机端工作台

在**设置 → 本机数据 → 远程与手机访问**开启认证后，可通过 `baton ui --host 0.0.0.0`（或经 HTTPS 隧道 / Tailscale 转发至 `127.0.0.1`）访问。本机回环继续免登录；外部请求须使用纯标准库 SVG 二维码与 12 位一次性配对码交换 `HttpOnly; SameSite=Strict` 会话 Cookie（服务端仅保存 SHA-256 摘要，带按 IP 指数防爆破限流）。默认仅放行 HTTPS 隧道与 Tailscale（`100.64.0.0/10` / `.ts.net`），局域网明文 HTTP 须桌面显式勾选风险；凭据、CLI 安装与工作区切换锁定为 `LOCAL_DESKTOP_ONLY`，手机端终审合入/回退默认禁用（`REMOTE_FINALIZE_DISABLED`）。视口 `< 640px` 自动切换单列四卡片移动工作台。

### Studio 助手、双语术语表与实验室

- **Studio 助手（`Ctrl+/`）**：支持已验证 HTTP 端点与只读命令行双通道，基于当前工作区实绩排查阻断与证据缺口；提供 13 项后端生成确认卡白名单操作与硬边界拦截；项目记忆及默认脱敏的聊天日志落盘在 `<repo>/.baton/assistant/`（自动写入 `.gitignore`），人设配置独立存放在本机。
- **双语术语表、术语透镜与命令面板**：内置 220+ 条中英双语**术语**，可通过**术语表**抽屉或 **Ctrl+K** 命令面板随时检索，支持 **Alt+T** 行内**术语透镜**开关，地址路由由 `src/vibebaton/studio_locations.py` 单一声明源生成。
- **工作流实验室（`#/lab`）**：离线浏览 8 套配方预设、校验节点拓扑、经 `#recipe=` 分享配方，并使用案例回放播放器查看 `.baton-case.json`（`baton export-case`）。

<details>
<summary>Stage 1–4.8 案例回放、液态流体换肤与四层脱敏导出动图</summary>

<table><tr>
  <td width="33%"><img src="docs/assets/studio-replay-demo.gif" alt="16 FPS 案例回放动图，展示一期教程 60 倍速粒子接力、门禁返修与同步轨迹。" width="100%" /><br /><sub><strong>案例回放（16 FPS）：</strong><code>.baton-case.json</code> 回放与门禁打回演示。</sub></td>
  <td width="33%"><img src="docs/assets/studio-liquid-theme.gif" alt="16 FPS 液态流体换肤动图，展示工作台明暗主题波浪过渡。" width="100%" /><br /><sub><strong>液态换肤（16 FPS）：</strong>明暗主题双层平滑过渡。</sub></td>
  <td width="33%"><img src="docs/assets/studio-dag-redaction.gif" alt="16 FPS 导出运行案例四层脱敏检查弹窗动图。" width="100%" /><br /><sub><strong>四层脱敏导出（16 FPS）：</strong>自动清洗密钥、路径、邮箱/内网 IP 与原始 diff/堆栈。</sub></td>
</tr></table>

</details>

## 配置与命令行参考

<details>
<summary>通用工作树预置（<code>[worktree]</code>）</summary>

在 `.baton/baton.toml` 或**设置 → 项目配置**维护仓库级 `shared_dirs`（目录联接/符号链接，如 `web/node_modules`）与 `copy_files`（如 `.env`）（`GET/PUT /api/workspace/worktree-presets`）：
```toml
[worktree]
shared_dirs = ["web/node_modules"]
copy_files = [".env"]
```
未改动的元数据追踪副本在任务提交前自动清理，运行期通过 `PYTHONPATH` 优先指向任务工作树的 `src/` 目录。

</details>
<details>
<summary>HTTP 与 CLI 模型提供方（OpenAI 兼容、Anthropic 原生接口与快速档）</summary>

在 `.baton/baton.toml` 配置 OpenAI 兼容 `/v1/chat/completions` 接口，或直接配置官方 `api.anthropic.com` 原生 Messages 接口（支持 `output_config.effort`、`x-api-key`、OAuth `Bearer` 与流式 SSE）：
```toml
[providers.deepseek_http]
type = "http"
base_url = "https://api.deepseek.com/v1"
api_key_env = "DEEPSEEK_API_KEY"
```
命令模板包含 `{speed}` 占位符的 CLI（见 [baton.example.toml](baton.example.toml) 中的 Codex 配置）可在界面开启**快速**档（`model@effort+fast`）。

</details>
<details>
<summary>三层定价、通宵通知、容器沙箱与 Antigravity MCP</summary>

- **三层 API 定价**：按 `custom > official_cache > builtin` 解析费率（`baton pricing sync --repo .` / `baton pricing show --repo .`），汇总 CLI JSON/JSONL 与 HTTP 用量费用。
- **通知通道**：在 `.baton/baton.toml` 配置 `[notifications]`，支持飞书、企业微信、钉钉、Slack、Discord、通用 Webhook、Windows 桌面弹窗与终端响铃（`baton notify-test --repo .`）。
- **容器沙箱**：`baton sandbox init --repo .` 生成 Compose 与 DevContainer 脚手架，仅挂载 `/workspace`、丢弃 Linux capabilities、启用 `no-new-privileges` 并以非 root 用户运行。
- **MCP 服务**：`baton mcp --repo <path>` 提供 9 个控制面工具（`baton_health`、`baton_start`、`baton_status`、`baton_logs`、`baton_resolve`、`baton_control`、`baton_final_package`、`baton_list_presets`、`baton_validate_graph`），配置模板见 [agy_integration/mcp_config.snippet.json](agy_integration/mcp_config.snippet.json)。

</details>

## 安全边界与适用范围

- **直连账号与计费**：CLI 与 HTTP 端点直接使用本机已有账号与密钥结算，不经第三方代理加价；配置快照与接口响应自动掩码凭据值。
- **路径守卫与容器隔离分工**：路径白名单守卫在任务回合结束后基于 Git 工作树审计与回滚；宿主机直接运行面向可信仓库，不可信仓库应先用 `baton sandbox init` 构建容器沙箱。
- **典型适用场景**：适合有明确自动化构建、Lint 或测试命令支撑的跨文件开发、重构与测试补齐。
- **主分支终审红线**：里程碑合并产物统一落在 `baton/runs/<id>`（`READY_FOR_FINAL_GATE`），须人类操作者确认后才会触碰 `main`。仅未记录 `start_sha` 的历史运行继续使用 `[daemon] dev_branch`。

## 版本演进与开发验证

**`v0.2.0` 至 `v1.2.0`**（Phase 1–23）均由 VibeBaton 在自身仓库接力自举完成；自 **`v1.3.0`**（Phase 24–29）起，本仓库工程迭代切换为宿主架构师统筹施工，同时保留 `baton promote-seed --dest <dir>` 作为独立产品自举功能。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/timeline-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="./docs/assets/timeline-light.svg" />
  <img src="./docs/assets/timeline-light.svg" alt="2026 年 11 月 21 日至 12 月 12 日 12 个版本标签演进时间线，从 v0.1-seed 标准库核心至 v1.3.0 三阶段工作台与手机端签收。" width="1280" />
</picture>

<details>
<summary>全部 12 个已发布版本（<code>v0.1-seed</code> → <code>v1.3.0</code>）</summary>

| 版本标签 | 日期 | 核心交付 |
| :--- | :--- | :--- |
| [`v0.1-seed`](https://github.com/KungerChen/VibeBaton/tree/v0.1-seed) | 2026-11-21 | 零依赖 Python 3.11+ 标准库核心、SQLite WAL 状态机、MCP 服务与 `baton promote-seed`。 |
| [`v0.2.0`](https://github.com/KungerChen/VibeBaton/tree/v0.2.0) | 2026-11-21 | 107 分钟自举产出节点图引擎（`graph_schema.py`、`graph_engine.py`、`3/3` 里程碑、`9/9` 任务、`63` 项测试）。 |
| [`v0.3.0`](https://github.com/KungerChen/VibeBaton/tree/v0.3.0) | 2026-11-21 | 标准库 HTTP/SSE 服务与 React 19 Studio（`141` 前端 + `106` Python = `247` 项测试）。 |
| [`v0.9.0-beta`](https://github.com/KungerChen/VibeBaton/tree/v0.9.0-beta) | 2026-11-22 | 配方广场、智能配给、发车预检、实时画布同步、双语战报与 `benchmarks/` 对照集。 |
| [`v1.0.0`](https://github.com/KungerChen/VibeBaton/tree/v1.0.0) | 2026-11-22 | 原生 HTTP 提供方、Token/USD 账单、自动冲突消解、`sandbox init` 与 [`scripts/install.ps1`](scripts/install.ps1)。 |
| [`v1.0.1`](https://github.com/KungerChen/VibeBaton/tree/v1.0.1) | 2026-11-22 | 可调宽分栏、每秒刷新实时时钟、7 步聚光导览与架构图示。 |
| [`v1.0.2`](https://github.com/KungerChen/VibeBaton/tree/v1.0.2) | 2026-11-22 | 通宵运行 Webhook/桌面通知与覆盖 6 种状态的 Studio `AttentionBanner`。 |
| [`v1.0.3`](https://github.com/KungerChen/VibeBaton/tree/v1.0.3) | 2026-11-22 | 三层定价引擎（`custom > official_cache > builtin`）、CLI JSON/JSONL 用量采集与 DSH 命名统一。 |
| [`v1.0.4`](https://github.com/KungerChen/VibeBaton/tree/v1.0.4) | 2026-11-22 | `baton export-case`、四层脱敏 `.baton-case.json` 导出与通用案例回放播放器。 |
| [`v1.1.0`](https://github.com/KungerChen/VibeBaton/tree/v1.1.0) | 2026-11-23 | 多专家并发会诊 `00_PANEL` 模式、确定性 `trace.json` 溯源与 `specialist_panel` 预设。 |
| [`v1.2.0`](https://github.com/KungerChen/VibeBaton/tree/v1.2.0) | 2026-11-24 | 引导模式工作台、通用 CLI 注册表与 220+ 条双语技术术语表。 |
| [`v1.3.0`](https://github.com/KungerChen/VibeBaton/tree/v1.3.0) | 2026-12-12 | Studio Workbench 1–29 期全套能力：助手、风险排序 Diff 批注、节点改模、实时输出与阻塞计数、`[worktree]` 预置、配额精准休眠与外网扫码手机签收。 |

</details>

```sh
python scripts/run_tests_parallel.py
npm --prefix web ci && npm --prefix web test
```

`scripts/run_tests_parallel.py` 默认以 14 路独立进程并行执行全部 `tests/test_*.py` 模块（Linux 约 4 分钟，Windows 将 `git.exe` 加入 Defender 排除项后实测约 9 分钟，串行约 28 分钟），并对并发波动失败模块自动单跑复核。

[GitHub Releases](https://github.com/KungerChen/VibeBaton/releases) · [更新日志](CHANGELOG.md) · [v1.0 发布说明](docs/RELEASE_NOTES_v1.0.md) · [入门教程](docs/TUTORIAL.md) · [路线图](docs/ROADMAP.md) · [安全模型](docs/SECURITY.md) · [MIT 许可证](LICENSE)
