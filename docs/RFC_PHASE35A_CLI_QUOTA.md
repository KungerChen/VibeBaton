# VibeBaton Studio · Phase 35a：全 CLI 三档通用额度面板与极简配额弹窗

**RFC v1.0 · 基线 `main@acbb6d14`（Phase 34c 及后续审阅/基线修复已合入）**

本期是「全 CLI 通用额度体系、多题询问卡与实验性终端探测」三期计划的第一期（Phase A），聚焦把 Studio 助手右下角的额度弹窗从「仅支持 OpenCode API、其余全部显示暂无额度详情」升级为统一的**三档自动级联额度体系**，并按极简文案原则呈现干净的多窗口进度条、重置倒计时与本地用量统计。

## Goals

1. **Antigravity CLI (`agy_sub`) 官方直查与防风暴缓存（M1）**：新增 `src/vibebaton/agy_quota.py`，只读执行 `agy usage --output-format json` 获取分组多窗口（`5h` / `weekly`）剩余百分比与重置时间，复用 `cli_runner` 无工作区目录的可信查找逻辑，配齐 singleflight、TTL、负缓存与进程树超时清理。
2. **全 CLI 三档通用额度合并（M1）**：在 `web_assistant.get_quota()` 中统一合并四类来源——(1) `agy_sub` 官方直查，(2) `opencode` / `opencode_cli` / `dsh_opencode` 复用 `server.assistant_quota`，(3) `claude_sub` / `codex_sub` 在正常成功调用的 JSONL 流中顺带采集的 `5h` + `weekly` 多窗口，(4) 其余 CLI 及冷启动按 provider 汇总本地 `UsageLedger` 返回 `local_ledger`（`calls` / `tokens` / `estimated_cost_usd`）；连本地台账也为 `0` 且无限流冷却时兜底显示“暂无额度详情”。
3. **极简通用 `QuotaPopover` 与新鲜度状态机（M2）**：升级前端 `QuotaPopover.tsx` 与 `assistantStore.ts`，支持多分组纵向 `5h → weekly` 单色细进度条、四态新鲜度区分（成功有数据 / 成功空 / 刷新失败保留旧值 / 刷新失败无旧值）、重开弹窗超 `60s` 自动重查，并严格执行极简文案与单行 Footer 规范。

本期不做：多题步进询问卡与确认卡/跳转胶囊视觉收拢（留 Phase B）；实验性 Windows ConPTY 终端额度探测（留 Phase C）；抓浏览器 Cookie；偷读其他 CLI 私有 OAuth token 调未公开内部接口（如 `v1internal:retrieveUserQuota`）；`?model=` 服务端过滤、后台轮询线程或持久化额度缓存。

## Constraints

本期改动全部在隔离工作树 `D:\Projects\VibeBaton-wt-p35a`（分支 `feat/phase35a-cli-quota`）中完成，零新增外部依赖，不改动主工作区未提交文件、历史运行记录、预算脚本默认值或已确认的门禁命令。

### 基线与动态体量预算

- **代码基线（`main@acbb6d14`）**：生产代码 `162,110` 行，测试代码 `204,472` 行，合计 `366,582` 行；`web_server.py` `8,159` 行，`engine.py` `5,335` 行，`assistant.py` `1,485` 行，`web_assistant.py` `659` 行，`quota_parser.py` `454` 行，`assistant_cli.py` `464` 行，`QuotaPopover.tsx` `102` 行。
- **动态预算（用户已批准）**：目标净增 `≤ +500` 行，机器硬限 `+1800` 行（`python scripts/size_budget.py --base acbb6d14 --max-net-total 1800`）。
- **超长文件与主包限制**：`web_server.py` 与 `engine.py` 各净增 `≤ 200` 行（目标 `web_server.py ≤ 10` 行、`engine.py = 0` 行）；`assistant.py` 保持 `< 1,500` 行；不新增超过 `1,500` 行的生产文件；`web/dist` 首屏同步 JS gzip9 `≤ 595,000` 字节。

### 安全、平台与经验库约束

- **`WIN-002`（CLI 超时后子进程残留）**：Windows 下 `agy usage` 子进程若可用需加入 Job 或采用 `cli_runner` 现有进程树清理逻辑，超时（`8s`）时终止整组进程并释放所有 singleflight 等待者。
- **`WIN-004`（`stderr=PIPE` 死锁）**：禁止在未消费情况下设置 `stderr=PIPE`；`agy_quota.py` 一律使用 `stderr=subprocess.DEVNULL`，避免管道写满死锁且绝不向客户端泄露 stderr。
- **`SAFE-002`（信任边界与远端鉴权）**：可执行文件严格复用 `cli_runner` 无工作区目录查找（`_which_without_curdir` + Windows `LOCALAPPDATA` 兜底，优先 `.exe`），绝不直接执行工作区 `.baton/baton.toml` 中任意路径；远端非桌面会话仅读取已缓存的 `agy` 快照与被动额度，不触发新的本机子进程执行。
- **`UI-003`（跨工作区隔离）**：全局账号级额度缓存与工作区解耦，前端请求与更新须保留既有并发保护，避免旧请求或切换工作区污染状态。

### 通用响应契约

```json
{
  "provider": "claude_sub",
  "source": "official_cli | official_api | stream_event | local_ledger | none",
  "remaining_percent": 64.0,
  "reset_at": 1798356133,
  "cooldown_until": null,
  "requests": null,
  "monthly_cost_usd": null,
  "unlimited": false,
  "fetched_at": 1797861000,
  "sync_failed": false,
  "groups": [
    {
      "id": "default",
      "windows": [
        { "window": "5h", "remaining_percent": 72, "reset_at": 1797868200 },
        { "window": "weekly", "remaining_percent": 64, "reset_at": 1798213800 }
      ]
    }
  ],
  "local_ledger": { "calls": 6, "tokens": 84000, "estimated_cost_usd": 0.28, "period": "7d" }
}
```

### 必须保证

1. `agy_quota.py` 采用固定参数 `[exe, "usage", "--output-format", "json"]`、`shell=False`、非交互 stdin、临时目录/用户主目录 `cwd`、Windows `CREATE_NO_WINDOW`、`stderr=subprocess.DEVNULL`、`8s` 超时杀进程树、stdout 读取上限 `64 KiB`。
2. 缓存使用单调时钟计时，全局账号级 singleflight：成功 TTL `60s`，`refresh=1` 最小间隔 `5s` 且仍遵守进行中的 singleflight，失败负缓存 `30s` 且不覆盖仍在内存中的最近成功快照；子进程执行期间绝不持有 `server.config_lock` 或缓存锁。
3. 严格白名单解析：校验 `status == "SUCCESS"`、`command.name == "usage"`；`remaining_fraction` 须为有限非布尔数字且 `0 <= x <= 1`（越界丢弃该桶，不钳制）；满额 `1` 允许 `reset_time` 缺失（置 `null`）；单桶损坏保留其他有效桶；绝不透传 `description`、stdout、stderr 或可执行文件路径。
4. `remaining_percent` 取合法窗口最小值；`cooldown_until` 严格来自既有真实限流事件，绝不由 `0%` 窗口推导或被 `reset_time` 覆盖；保持 `quota_parser.py` 对非可靠错误文本重置源的既有判定不变。
5. `opencode` / `opencode_cli` / `dsh_opencode` 统一复用 `server.assistant_quota`；`claude_sub` / `codex_sub` 在正常成功调用的 JSONL 流中顺带采集 `5h` 与 `weekly` 多窗口；其余 CLI 及冷启动无窗口时自动返回 `local_ledger`（`UsageLedger` 按 provider 汇总）。
6. `QuotaPopover` 严格执行极简文案与单行 Footer：禁止解释数据来源或技术机制的冗长说明（如“来自官方 rate_limit_event”、“该 CLI 未提供官方接口”等）；Header 右侧正常留空，仅在异常/降级态显示短词 `刷新失败` / `本地用量`；进度条沿用单色 `var(--muted-foreground)`（`≤ 25%` 转 `var(--warning)`），满额无 `reset_time` 省略倒计时；Footer 保持 `whitespace-nowrap` 单行并使用原生扁平刷新图标按钮（零下划线链接）。

### 只需接受

1. 自动化回归全部使用脱敏 fixture 与模拟子进程，不依赖本机真实 `agy` 账号或联网查询。
2. 首次启动且从未产生任何 `UsageLedger` 记录与限流冷却的 CLI，仍兜底显示“暂无额度详情”。

## Milestones

### M1 · 后端三档通用额度采集、缓存与统一返回契约

1. 新增 `src/vibebaton/agy_quota.py`：实现可信 `agy` 可执行文件解析（复用 `cli_runner` 无工作区目录查找 + Windows `LOCALAPPDATA` 兜底，优先 `.exe`）、`8s` 超时进程树清理（`WIN-002`）、`stderr=DEVNULL`（`WIN-004`）、`64 KiB` stdout 上限、singleflight + `60s` 成功 TTL + `5s` 刷新防抖 + `30s` 失败负缓存（不覆盖旧快照）及严格白名单解析。
2. 扩展 `src/vibebaton/web_assistant.py`（及必要处 `assistant_cli.py` / `quota_parser.py` / `web_server.py` 显式传 `local_desktop`）：`get_quota()` 按三档级联统一合并 `agy_sub` 直查、`opencode`/`opencode_cli`/`dsh_opencode` 复用、`claude_sub`/`codex_sub` 成功流多窗口（`5h` + `weekly`）采集及 `UsageLedger` 本地用量兜底；远端请求仅读取已缓存快照与被动额度。
3. 补齐后端单元测试：覆盖真实样本脱敏 fixture、满额缺 `reset_time`、越界/布尔/非有限值丢弃且保留有效桶、10 并发 singleflight、`8s` 超时杀进程树释放等待者、失败退避不覆盖旧快照、恶意工作区 CLI 路径拒绝、远端不触发新子进程、OpenCode CLI 复用、Claude/Codex 多窗口流采集与冷启动台账回退。

### M2 · 前端极简通用 `QuotaPopover` 与新鲜度状态机

1. 更新 `web/src/components/assistant/{types.ts,assistantStore.ts,QuotaPopover.tsx,strings.ts}`：扩展 `groups`、`local_ledger`、`fetched_at`、`source` 字段；重开弹窗超过 `60s` 自动重查并保留既有并发限流保护；按组标题纵向渲染 `5h → weekly` 单色细进度条（`≤ 25%` 转 `var(--warning)`），满额无 `reset_time` 省略倒计时；冷启动或无窗口时渲染 3 列紧凑 `local_ledger`，零记录最终兜底“暂无额度详情”。
2. 落实极简文案与四态新鲜度（成功有数据 / 成功空 / 刷新失败保留旧值 / 刷新失败无旧值），禁止技术解释废话；Footer 严格单行 `whitespace-nowrap` 且使用原生扁平刷新图标按钮；在 `280px` / `320px` / `360px` 宽下深浅主题无横向溢出。
3. 补齐前端单元测试：覆盖多分组双窗口渲染、满额省略倒计时、低额度预警、`local_ledger` 兜底、四态新鲜度、重开 TTL 自动重查与并发保护。

## Verification & Acceptance Criteria

1. **AC01　`agy` 解析与信任边界。** 正确解析多分组 `5h`/`weekly` 与省略 `reset_time` 的满额桶；越界/布尔/非有限值丢弃该桶且保留有效桶；不透传 `description`/stderr/路径；恶意工作区 CLI 配置与项目同名程序不能触发未授权执行；远端不触发新子进程。
2. **AC02　缓存、singleflight 与超时清理。** 10 并发首查仅启动 1 个子进程；`refresh=1` 遵守 singleflight 与 `5s` 最小间隔；`8s` 超时终止进程树并唤醒等待者；失败 `30s` 负缓存不覆盖旧成功快照；子进程期间不持有 `config_lock`。
3. **AC03　全 CLI 三档级联与多窗口采集。** `opencode_cli`/`dsh_opencode` 复用现有 OpenCode 额度快照；`claude_sub`/`codex_sub` 正常成功调用的 JSONL 流采集 `5h` 与 `weekly` 双窗口；冷启动及其他 CLI 自动落入 `local_ledger`；`cooldown_until` 严格来自真实限流事件。
4. **AC04　极简 `QuotaPopover` 与四态新鲜度。** 弹窗无冗余技术说明文字；Header 正常留空；Footer 单行不换行且使用扁平刷新图标按钮；准确区分成功有数据 / 成功空 / 刷新失败保留旧值 / 刷新失败无旧值；重开超 `60s` 自动重查；`280/320/360px` 深浅主题无横向溢出。
5. **AC05　前端与后端测试全绿。** 新增 `agy_quota`、三档合并、`QuotaPopover` 与 `assistantStore` 单测全部通过，不回归既有 OpenCode 额度与限流冷却行为。
6. **AC06　质量、体量与包体积门禁。** 五道正式门禁全部通过；`python scripts/size_budget.py --base acbb6d14 --max-net-total 1800` 通过（目标 `≤ +500`，上限 `+1800`）；`web_server.py`、`engine.py` 各净增 `≤ 200`，`assistant.py` `< 1,500`，`SYNC_JS_GZIP9 ≤ 595,000` 字节。

里程碑审核按顺序运行以下命令，开发与任务内只跑定向验证。

```bash
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
python scripts/gen_studio_locations.py --check
```

终审由宿主运行 `python scripts/size_budget.py --base acbb6d14 --max-net-total 1800` 并核对首屏同步 JS gzip9 `≤ 595,000` 字节。回退方式：在隔离工作树 `git revert` 本次合并提交，保留聊天历史、用户设置与主工作区未提交文件。
