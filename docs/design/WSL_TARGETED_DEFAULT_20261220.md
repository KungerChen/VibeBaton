# VibeBaton · 全项目定向测试与全量回归共用加速策略

**RFC v1.1 · 2026-12-20 用户授权的独立修复**

基线是本地 main 7da84ec0。在统一修复窗口自举期间独立解决定向测试在 Windows 反复耗时的问题。这里的验收约定用于此次单独交付，原有阶段编号不变，不启动 Phase 34。

## Goals

同一批 T03 验证在 Windows 正式定向耗时 1782.243 秒，在 WSL2 上同一份文件的 6 模块、183 例首次全过，含准备清理 38.024 秒。T08 在相同候选上切换 WSL2，7 模块 82 例 16.061 秒。以后不要求使用者先判断命令和平台。沿用命令、测试选择和现有开关，把平台分流、并发去重和结果核验放在代码中。

## Constraints

- 在各自允许路径内施工，宿主维护记录、最后验收和集成。使用项目现有标准库和脚本，不加常驻服务、网络下载或操作系统级限制。对照 TEST-002、TEST-003、TEST-010、TEST-011、TEST-013。新逻辑应短小、清晰，优先复用原有的候选核对、分流、计量、并发和逐例汇总。严禁通过删断言、改预算、压行、停用全量保护、绕过回执、后台多跑来减时。
- 开关语义由本次授权更新。确认可加速的命名模块不再保留 Windows 默认。Linux 及原生内部子进程不得递归进入新的执行器。设备设置必须在隔离 HOME 之前读取，沿用现有凭据边界。测试结果有误时不能切平台重试掩盖错误。退出码零但失败或未执行不通过。多个请求的等待与全量锁分离，不改全量验收频率。
- 专用脚本沿用 scripts/wsl_trial*.py 以便现有离线包包含。阶段内接口见下表，均用 Python。联调时可以精简内部实现，但调用方和被调用方必须一致，校验不能减。
- 只有本里程碑的门禁执行全量。执行者只在必要时做一个精确的小复现，不能自己重跑自动登记的定向命令。自举工具位于此机 Git 公共目录的 wsl-targets/check.py，任务验收时由引擎在封存副本上执行定向 WSL2 验证。不得写入主工作区或其他工作树，不更改真实用户的开关和身份。
- 最终按项目体量规则检查生产与测试净增、过长生产文件、engine.py 和 web_server.py 增量与 UI 主包。按真实复用整理同类测试或旧逻辑，不削弱覆盖。基线生产与测试合计 363299 行，JS gzip9 684689 字节。

- **2026-12-20 04:58 PST 用户修订，仅限本次合并交付。** 原话为“仅这次合并交付允许最多净增 1,000 行，仍消除真实重复并保留全部测试和防护”。以合并前的 `7da84ec0` 为基线，统一修复窗口、Python 测试加速和审核重试判定合计共用一个 1,000 行上限。阶段候选同时对 `d1ddbec4`（相同的 363,299 行）核对，不分拆额度。最终执行 `python scripts/size_budget.py --base 7da84ec0 --max-net-total 1000`。此修订只改变本次净增上限，其他限制、原始样本、测试、门禁与独立审核均保留。项目默认仍为净增不超过 0。

## Milestones

M1 接入与签收。互不相交的路径并行施工，再在同一里程碑联调和一次验收。

| 模块 | 对接约定 |
|---|---|
| T01 分流 | scripts/wsl_trial_targeted.py 提供 `parallel(root, options, *, context=None) -> int`。仅对本项目 Windows 已明确的定向模块调用。普通命令从 run_tests_parallel.py 传解析后的 options。Studio 从 run_wsl_regression.studio() 接入，通过 STUDIO_GATE 的 context['modules']（有序去重的 test_x.py 列表），context['enabled'] 和原命令参数确定范围。向当前 ticket 的 wsl-runs 目录写与原报告同构的定向报告，gate.mode='targeted'，active=current_studio_gate(sha)。报告、计划含 selection='targeted' 与 fallback_reason（可空）。保留每个用户选项和必要的计量汇总。T03 负责授权和回执校验。|
| T02 快照和去重 | scripts/wsl_trial_snapshot.py 提供 `with snapshot(root, sealed=False) as snap`，snap.sha 是供原脚本 pack-objects 的提交号，snap.tree 是内容树号，snap.env 是子进程用的完整环境字典。临时对象和索引在隔离目录，WSL 子进程使用 snap.env，调用方不得改全局环境。另提供 `single_flight(root, identity, run) -> int`，identity 为可 JSON 编码的精确语义字典，run 为无参函数返回 int。合并同时在途的独立请求，留存真实结果或可核对回执。受检请求不得跨 ticket 代签。|
| T03 Studio | src/vibebaton/regression_commands.py 提供 `targeted_modules(command, workdir) -> list[str]`，只为可精确确认的模块级命令返回 test_x.py 列表，否则返回空列表。gate_run_slot 中为受管任务建立 STUDIO_GATE，沿用原结构加 modules 列表，无全量锁。wsl_trial_studio.current_studio_gate 支持准确目标和真实事件，verify_regression 与 evidence 恢复核验按可信命令重建。全量路径不退化。|
| T04 直接发现 | scripts/regression_discovery.py 分流，必要时加 scripts/wsl_trial_discovery.py。常见可等价的模块用 T01 路径，精确筛选和单用例利用原 CLI 语义在 WSL2 执行，复用 T02 快照。若需给 wsl_trial.py 和 wsl_trial_guest.py 增加模式只动选择执行所需的部分。T01 使用现有 modules 模式，保留兼容。|
| T05 用户界面 | 现有设置和门禁输出共用，用户能看到实际测试范围、执行平台及原因。启动和打包由联调收尾。 |
| T06 联调 | 对照原命令、测试入口、收据、安装、启动与恢复，补足各模块间漏接点和回归。大型验收、单独工作树运行和真实 UI 验证由宿主负责。 |

## Verification & Acceptance Criteria

1. **AC01　同一个开关。** Windows 使用现有 Studio 高级加速开关，默认开，不重置显式关闭的设置。覆盖正式与独立全量、命名模块、可保留原语义的 unittest 和 pytest 选择。关闭时正常 Windows 执行，Linux 始终原生并行。只影响带项目入口的 VibeBaton 仓库，不改变外部项目。已有全量保护、命令、锁、测试范围与审批边界不变。

2. **AC02　平台和范围。** 加速开启优先 WSL2，采用 Linux 文件系统中的隔离副本运行，Windows 必须项和 Linux 跳过项再按现行可靠边界补测，按用例对齐，保留两端失败。不得无理由回 Windows 或在测试失败后切平台取代结果。预检不可用须在测试前明确说出原因和将用的平台。用户主动关闭、平台专属、缺少工具和无法保留原始语义要分别说明。在命令输出和 Studio 门禁日志可见实际平台和回退原因。

3. **AC03　入口一致。** 项目内 python scripts/run_tests_parallel.py 带模块名、Studio 旧计划上的相同命令与已能识别的 unittest/pytest 常见命令都接入。保留文件、类、用例、筛选器、次数、并发、重试、退出码及现有输出语义。选一个不能扩成全文件，定向不能暗中变成全量。收集、调试、特殊插件或无法等价执行的参数保留原语义，明确原因。全量枚举与发现仍走统一全量入口，任务中禁止全量。

4. **AC04　测到当前文件。** 门禁始终核验已封存的准确候选。独立定向必须使用当前文件，包括已暂存、未暂存、删除与未跟踪新用例及其依赖，不能回退到旧 HEAD。禁止修改原工作树、真实索引、分支、用户配置与凭据。忽略运行产物和秘密，不跟随越界链接。运行中输入变化不得误报新代码已验收。

5. **AC05　去重且不借票。** 并发的相同快照、选择、版本、平台策略和测试选项仅执行一次，后来者等待并核对同一结果，失败同样可见。不同输入互不借用。不使用旧缓存冒充新执行。执行者崩溃后锁可恢复。Studio 受检命令的运行、事件、候选与独立自测严格区分，不能凭自测、成功字符串或旧文件代签不同门禁。命名模块不排全量锁。

6. **AC06　门禁和回执。** Studio 由宿主解析命令、工作区、候选、设置与本轮身份。可加速的定向模块命令必须取得可重验的定向回执，校验计划的用例范围、平台、执行器、跳过及补验、结果和原因。无故留在 Windows、零测试、丢失模块、篡改、串候选或串门禁均不能通过，历史已签收记录不改。普通脚本不得因本改动强制加入本项目的回执体系。

7. **AC07　启动、说明和回退。** 保持桌面 7860 启动器现有四层检查，纳入新执行文件。Studio 高级设置中英说明与工作约定同步，区分命令不变和实际执行平台。用户可以关闭加速，执行中不切换。安装包与外部工作树行为可用。回退时先等已认领动作结束，保留输出和设置，切回上一版本。

8. **AC08　独立核验。** 用户授权的宿主在另一个工作树模拟其他 AI 和 Studio 调用。对比 T03/T08 同等模块的用例、退出码和耗时，验证未提交代码失败能暴露，重复提交、失败、关闭、预检故障与恢复不会错放。无系统级拦截，不承诺自写的任意外部程序均被接管。保留正式五道门禁、原有测试和独立评审。

里程碑审核保持以下五项。

```bash
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
npm --prefix web test
npm --prefix web run typecheck
npm --prefix web run build -- --configLoader runner
python scripts/gen_studio_locations.py --check
```

独立运行和研究性验证不能冒充正式门禁。回退保留未提交内容、已有设置和在途回执，恢复至本次集成前的版本。
