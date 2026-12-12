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
