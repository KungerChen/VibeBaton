# 外部试点：AI_BOT 工作树预置与离线单测闭环（2026-12-12）

> 立项依据见 [.baton/00_RFC.md](../.baton/00_RFC.md)（Phase 27：任务工作树通用预置与外部真实项目试点）。这是合入后人工验收记录，不是 RFC。

## 设置

- **试点仓库**：`D:\Projects\AI_BOT-Pilot`（从 `D:\Projects\AI_BOT` 隔离拷贝安全文件与 `.venv`、`303.2 MB`，`AiGet.py` 脱敏处理，未复制 `test.py`、`QR.png` 与原始凭据；按真实无全局/本地 `user.name`、`user.email` 状态初始化 Git 起点 `0abdda3`）。
- **预置对象**：
  - 未入库虚拟环境 `.venv/`（Python `3.13.2`，含 `ollama`、`PyYAML`、`requests`）。
  - 未入库本地测试环境文件 `.env.test`（自动探测）与 `Config/Config.yaml`（设置页手动追加）。
- **需求**：修复 `AiGet.py` 中 `returnConfigPath()` 在非反斜杠路径下未拼接 `/Config/` 以及 `returnConfigData()` 未用 `with` 关闭文件、未用 `yaml.safe_load` 的问题，新增离线隔离单元测试 `tests/test_aiget.py`，验证命令 `.venv/Scripts/python.exe -m unittest discover -s tests -v`。

## 规则

1. 只通过 Studio 界面操作（`http://127.0.0.1:7877`）；发现产品阻塞缺陷时先在仓库分支修好门禁再重跑完整闭环并如实记入本报告。
2. 决定卡与选项按 Studio 推荐值处理；只读核查不计作人工介入。

## Run 1 与 Run 2 过程与对照

| 环节 | Run 1（修前 `d50621e`） | Run 2（修 `gates.py` 后） | 验证要点 |
| --- | --- | --- | --- |
| 打开项目与预置探测 | 就绪区检出 `.venv`、`.env.test`，一键保存进 `.baton/baton.toml`；设置页追加 `Config/Config.yaml` 并提示安全边界 | 复用已保存的 `.baton/baton.toml` | Phase 27 自动探测 + 一键写入 + 设置保存通过 |
| Git 身份与 `.baton/` 隔离 | 发车自动设置默认提交身份（`VibeBaton <vibebaton@localhost>`）；`.git/info/exclude` 排除 `state.sqlite*` | 无报错正常建工作树与提交 | Phase 19 F07 / F02 复验通过 |
| 头脑风暴与推荐 | `gemini-4-carbon@medium` 3 轮问答，推荐小项目精简流程、`Balanced`、`Smart guard` | 直接复用 `Clear: 5/5` 蓝图与阵容 | 推荐阵容：L1 `Claude Opus 5.5`、L2 `GPT-6.2 Sol` |
| 施工、实时输出与副本隔离 | T1（`140.6s`, `$0.1616`）在抽屉和底坞可见实时输出；工作树内 12/12 单测过；`.env.test` 与 `Config/Config.yaml` 未被提交 | T1（`234.2s`, `$0.1999`）一次改好 `AiGet.py` 与 `tests/test_aiget.py` | 实时输出 + `.venv` 联接 + `copy_files` 副本净度通过 |
| 里程碑门禁 `.venv/Scripts/python.exe` | **阻断（0.02s 退出 1）**：`cmd.exe` 将前导 `/` 当作开关分隔符；经两轮自动修复与 `agy_sub` 自动诊断精确定位后点「停止并重规划」 | **1.0s 一次通过（exit 0）**，0 自愈、0 驳回 | 修复 [gates.py](../src/vibebaton/gates.py) 后真实门禁跑通 `.venv` |
| 终审评审与签收合入 | 未到达 | L1（`claude-opus-5-5@medium` `25.8s`, `$0.1151`）`PASS`；签收 Diff 仅含 `AiGet.py` 与 `tests/test_aiget.py`；批准合并至 `4004d1d` | 人工介入 `0`（仅终审签收 1 次） |

## 摩擦与修复记录

| # | 环节 | 发生了什么 | 解决方式 | 严重度 |
| --- | --- | --- | --- | --- |
| F01 | Run 1 里程碑门禁 | `.venv/Scripts/python.exe -m unittest discover -s tests -v` 在 Windows `cmd.exe` 下因未加引号的前导正斜杠报 `'.venv' 不是内部或外部命令`，且修复工无法改外部 `01_PLAN.dag.json`，连耗两轮修复才报失败；自动诊断 `agy_sub` 准确指出了该根因 | 在 [gates.py](../src/vibebaton/gates.py) `_run_gate_command`（`win32` 非 Git Bash 路径）新增 `_normalize_windows_cmd_executables`，仅将命令起始处相对可执行文件 token 的 `/` 规范为 `\`（保留参数、`/c` 与 URL 不变），重跑 Run 2 一次通过 | **高（已当场修复并回归）** |
| F02 | 蓝图重建流转 | Run 1 点「停止并重规划」回到 `#/blueprint` 后，Run 2 初始页面未直接显示发车面板/「复核并发车」按钮，需点「直接编辑 RFC」确认 `100/100` 后才重现发车入口 | 在界面操作「直接编辑 RFC」后顺利发车 | 低（可发现性） |
| F03 | 签收页证据矩阵 | `#/signoff` 页面将 5 条验收标准重复渲染成了 10 行（摘要显示 `8 of 10 criteria have a gate receipt that passed`），人工核对项第 4 条亦列出两次 | 不阻塞合入，正常批准合并 | 低（界面去重展示待查） |
| F04 | Codex 启动输出 | T1 实时输出前两行出现本机 `~/.codex/config.toml` 的 `unrecognized configuration setting` 提示，随后模型调用与执行正常 | 未干预 | 信息 |

## 结果数字（Run 2）

- **交付结果**：试点仓库 `main` 从 `0abdda3` 合入至 `4004d1d`，改动 2 个文件：`AiGet.py`（-10/+15）与 `tests/test_aiget.py`（+96）；`.env.test` 与 `Config/Config.yaml` 均未入库，原仓库 [D:\Projects\AI_BOT](../../AI_BOT) 保持零改动，`.venv` 依赖完整可用，合入后实跑 `.venv\Scripts\python.exe -m unittest discover -s tests -v` **6/6 通过（0.002s）**。
- **耗时**：发车到就绪签收 `271.3s`（`4m 31s`，其中 T1 `240.2s`、门禁 `1.0s`、L1 评审 `25.8s`），审批合并到 `COMPLETED` 共 `5m 10s`。
- **费用**：`$0.3151`（2/2 次调用均上报用量：`gpt-6.2-sol@high+fast` `$0.1999` + `claude-opus-5-5@medium` `$0.1151`）。
- **人工介入**：执行期 `0` 次（终审签收批准 1 次）。

## 结论

1. **Phase 27 通用工作树预置在真实带 `.venv` + 本地 YAML/Env 配置的项目上一次闭环成功**：自动识别、`.venv` 联接复用、`Config/Config.yaml` 按字节复制进任务与门禁工作树且不污染 Git 分支均符合 RFC 预期。
2. **Phase 19 的 `ensure_commit_identity` 与 `.git/info/exclude` 在外部真实项目上已生效**，消除了 `WorkSchedule` 试点中「无 Git 身份导致提交失败」的高严重度阻断。
3. **跨平台门禁语法假设被当场抓出并修补**：模型与模板按提示词约定输出 `.venv/Scripts/python.exe` 这类 POSIX 正斜杠相对命令，已在 `gates.py` 兼容转换；后续两处 UI 小摩擦（F02 停止重规划后 `#/blueprint` 重现发车面板、F03 签收矩阵去重）可另行小修跟进。

---

## v1.3.0 多里程碑与 Tailscale 手机端实战（Run 3，2026-12-13）

> 基于 `origin/main`（`79a5b0d`）在隔离工作树 `D:\Projects\VibeBaton-v130-pilot` 启动 `0.0.0.0:7882`（`VIBEBATON_ALLOW_REMOTE=1`），沿用 `D:\Projects\AI_BOT-Pilot`（起点 `4004d1d`）验证 Phase 24–29 全链路及 Phase 30 立项前人工介入基线。

### 运行配置与交付结果

- **运行标识**：`run-request-8c3aa4c19d5703876f7fd8e55f4dc5b34d0569d42816a1e7faadc82693de2537`（`Full flow` / `overnight`，`Balanced`，`Smart guard`，RFC `100/100`）。
- **双里程碑范围**：`M1`（`AiGet.py` 密钥环境变量读取、30s 超时与 `raise_for_status()`、纯 `json.loads` SSE 解析器及配置回退，3 个任务）+ `M2`（`WeChatServer.SendMessages` 空好友与回执 `Ret` 护栏、`main.py` 去除 `eval()` 并新增无副作用 `DialogueSession`，4 个任务）。
- **交付结果**：2 个里程碑、7/7 任务全部通过后合入试点仓库 `main`（`503510c`），改动 6 个文件（`AiGet.py`、`WeChatServer.py`、`main.py`、`tests/test_aiget.py`、`tests/test_wechat_and_main.py`、`LOG.md`），`.env.test` 与 `Config/Config.yaml` 保持未入库；合入后在 `D:\Projects\AI_BOT-Pilot` 实跑 `.venv\Scripts\python.exe -m unittest discover -s tests -v` **50/50 通过（0.052s）**，原目录 [D:\Projects\AI_BOT](../../AI_BOT) 保持零改动。
- **耗时与用量**：发车至就绪签收 `7,324.0s`，含终审合并总耗时 `7,660.4s`（`127.7m`）；共 `39` 次角色调用（`37` 次上报用量），合计 `$8.0171`。
- **Phase 28/29 机制实证**：
  - `claude_sub:claude-opus-5-5@medium` 在 `M1` 首次里程碑评审触发 `five_hour` 限额（`wait_sec: 4453.1s`，重置时刻 `01:00`），Studio 展示 `Provider Quotas` 卡片并自动切换至备用 `codex_sub:gpt-6.2-astra@xhigh`（全场共触发 `role_fallback` 9 次）。
  - `dsh_opencode:deepseek-v4.1-flash@max` 在 `M2-dialogue-tests` 遇到 `windows-acl` `pwsh` 授权报错后，自动升级至 `codex_sub:gpt-6.2-sol@high+fast` 并通过。

### 里程碑退回收敛与 Phase 30 人工介入基线

- **人工介入统计（`interventions.count_human_interventions`）**：`total = 1`（`failure_action = 1`，其余 5 类均为 `0`），`required_signoffs = 1`（终审批准合并）。唯一一次执行期人工介入发生在 `M1` 第 1 次尝试耗尽 2 轮修复后，由 `failure_diagnostician`（`gemini-4-carbon@medium`）定位 `GetLocalDeepSeek` 回归并预填备注，人工确认 `Retry with a note` 后恢复。
- **分级评审收敛数据（`codex_sub:gpt-6.2-astra@xhigh` 备用单审）**：
  - `M1` 合计 5 次 `milestone_rejected`（第 1 轮尝试耗尽 2 次修复未过；人工重试后经历 `r0` 捕获 `ConnectionError`/`JSONDecodeError` → `r1` 追出 `ReadTimeout`/`ChunkedEncodingError` → `r2` `PASS`，置信度 `0.98`，保留 1 条非阻断 `nitpick` 未触发第 3 轮返工）。
  - `M2` 在 2 轮修复内收敛：`r0` 捕获 2 项真实阻塞缺陷（`WeChatServer.SendMessages` 忽略非零 `BaseResponse.Ret`、`main.py` 的 `splitlines()` 截断字面量 `U+2028`）→ `r1` 追出分段流 `\n\n` 换行渲染差异 → `r2` `PASS`（置信度 `0.96`，0 阻塞项）。
  - **结论**：阻断/建议分级避免了非阻断意见引发额外返工，但单席 `gpt-6.2-astra@xhigh` 在多轮修复后仍出现边缘假设逐轮递进的现象，暂不足以取消「暂缓」决议；后续补充 `claude_sub` 主审未触额时的多里程碑样本后再拍板「里程碑双审席位」。

### Tailscale 手机端（`http://100.93.101.21:7882`，`390x844`）与桌面端走查

- **配对与鉴权闭环**：桌面端 `#/settings/data` 自动识别 `TAILSCALE: http://100.93.101.21:7882`，生成 12 位一次性配对码与内联 QR SVG；未配对状态下访问 Tailscale 地址返回 HTTP `401` 并展示配对页（无 `demo` 回退）；通过 `?pair=` 登录后地址栏参数自动剥离，完成后桌面端吊销设备并关闭远端开关，列表归零。
- **手机端 4 卡片与保护门禁**：`< 640px` 单列展示运行状态、待办、实时进度与终审签收卡片；就绪阶段展开 `WeChatServer.py` 单列 Diff 正常，且因默认关闭手机终审，`Approve & merge` 与 `Request changes` 按钮均保持禁用并提示回桌面操作。
- **桌面端签收与 F03 复验**：Run 3 的 4 条验收标准在 `#/signoff` 去重显示为 4 行（Phase 27 F03 未在 Run 3 重现，仅历史遗留 Run 2 记录仍为重复）；6 个变更文件按风险 5 级排序展示正常。

### 发现的界面与引擎摩擦（F05–F11，供后续小修）

| # | 环节 | 现象 | 影响 |
| --- | --- | --- | --- |
| F05 | 手机端构建期实时输出 | `MobileWorkbench` 请求 `GET /api/runs/<id>/live-output?offset=0` 返回 HTTP `400`（`Provide exactly one of target or call`） | 手机端构建卡片显示 `No active call output yet.`，桌面底坞正常 |
| F06 | 手机端 `390x844` 排版 | 顶栏组合框与长门禁命令撑宽页面至约 `1430px`，产生横向滚动并把 `中文`/`Lock` 按钮挤出可视区 | 手机端需横向滑动且顶栏控件部分不可见 |
| F07 | 未配对登录页文案 | 登录提示写为 `Settings -> Data`，而设置侧栏当前标签为 `This device` | 指引路径名称不一致 |
| F08 | 里程碑修复第 2 轮 | `M1` 第 2 轮修复发生 `target_id` 大小写不一致（`'m1'` vs `'M1'`），未自动注入上轮阻塞清单 | 工人自行定位原始评审 JSON 完成修复，结果未受阻断 |
| F09 | 失败决策卡文案 | 诊断建议为 `Retry with a note` 时，决策卡仍显示 `Repeats every time` 并高亮 `Stop & replan` | 视觉主按钮与推荐动作不一致 |
| F10 | 签收页文件计数与切换 | 合并前摘要显示 `5 files changed`（Diff 视图为 6 个），合并后更新为 6；挂载大 Diff DOM 时直点 `Settings` 触发脚本超时 | 仅展示与切换体验瑕疵，不阻塞合并 |
| F11 | `DSH` 沙箱授权 | `deepseek-v4.1-flash@max` 在 `AI_BOT-Pilot` 工作树触发 `windows-acl` `pwsh` 报错，随后自动升档恢复 | 消耗单次重试并自动降级为 L2 兜底 |

