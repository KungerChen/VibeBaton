# 项目协作入口

**Python 全量回归必须使用项目加速工具 `scripts/run_wsl_regression.py`。** 宿主、Studio 和其他 AI 在编写计划、登记门禁和执行测试时，按[验证](#验证)选择 `--milestone` 或 `--standalone`。
禁止直接用 `python -m unittest discover`、`pytest` 等跑全量，也禁止把全部模块列成定向测试或分批跑完来绕过入口。定向命令和范围保持原样，Windows 默认同样优先 WSL2。具体分流和验收见[项目测试加速](docs/design/WSL_TARGETED_DEFAULT_20261220.md)。

- 现状、运行方式与结构：[README.md](README.md)。
- 当前进度只看 [LOG-INDEX.md](LOG-INDEX.md) 最后几条，本文件不另记。各期排期与预算见[三方会审决议](docs/design/TRI_REVIEW_DECISIONS_20261218.md)第五节。[.baton/00_RFC.md](.baton/00_RFC.md) 是最近一次自举运行的规范，正在施工时按它验收。
- 整体设计：[Studio 总体方案书](docs/STUDIO_MASTER_PLAN.md)（后续各期的蓝本）、[路线图](docs/ROADMAP.md)、[Guided Lineage 契约](docs/guided2/lineage_contract.md)。
- 历史各期 RFC 与简介：[docs/RFC_HISTORY.md](docs/RFC_HISTORY.md)。
- 施工记录：先查 [LOG-INDEX.md](LOG-INDEX.md)，再按 ID 查 [LOG.md](LOG.md)。
- 工程经验见 [经验库](docs/ENGINEERING_LESSONS.md)。宿主立项、排错和终审前，在仓库根目录运行 `python scripts/search_lessons.py --files src/vibebaton/gates.py --query "门禁 超时"`（按任务替换，可单用一个条件）。用 `--id WIN-001 TEST-003` 读原文，把适用约束落实到 RFC 或任务验收条件，核对生成的计划。自举引擎不会自动注入这些条目。
- 经验由宿主在收尾时查重、核实、脱敏后统一维护。沿用正文中的 `<!-- lesson: ... -->` 标记和稳定 ID，依次运行 `python scripts/search_lessons.py --build` 和 `python scripts/search_lessons.py --check`。索引仅由正文生成。工具回归用 `python scripts/run_tests_parallel.py test_search_lessons`。
- 代码位置：Python 实现在 `src/vibebaton/`，回归测试在 `tests/`，Studio 前端在 `web/`。

## 施工方式

- 从 2026-12-13 起，后续开发按用户要求重新使用 **VibeBaton 自举运行** 完成（自举失败由宿主排查修复后继续自举；`promote-seed` 在发车前从干净 `HEAD` 更新 `.bootstrap-runner`）。宿主会话负责立项、规范复核、盯控、异常修复、终审与合入，流程与模型分工参考 [docs/UPCOMING_PHASES_PLAN.md](docs/UPCOMING_PHASES_PLAN.md) 8.2。
- 每期在独立分支和工作树里施工，不在主工作区直接改；主工作区里可能有别的会话未提交的文件，不替它提交，也不覆盖。

## 验证

- 在仓库根目录跑 Python 前，先用 PowerShell 设置 `$env:PYTHONPATH = Join-Path (Get-Location) 'src'`，让当前工作树的 `src` 优先。
- 日常开发和各任务只运行相关模块，例如 `python scripts/run_tests_parallel.py test_gates test_regression_lock`。命名模块不排全量队列，沿用原命令并遵从 Studio 加速开关。加速开启时优先 WSL2，明确的平台专项与必要补验留在 Windows。不要另开并发进程重跑同一验证。引擎已登记整组命令时，执行者只做必要的单例复现。
- 启动全量前先核对目标提交、在跑的任务和已有回执，避免重复启动。独立回归不能替代门禁签收。
  - **里程碑审核**只在已登记的门禁中执行 `python -I -B -X utf8 scripts/run_wsl_regression.py --milestone`，每个里程碑在审核节点跑一次。保留已确认的命令与历史计划。
  - **独立全量**统一执行 `python -I -B -X utf8 scripts/run_wsl_regression.py --standalone`，默认要求干净的 HEAD。测试其他已提交分支加 `--ref 分支名`，指定 `--ref HEAD` 只验证已提交内容，必须说明未提交改动未覆盖。加 `--check` 只做预检。工具自动创建并清理隔离工作树，按需联接匹配的 `web/node_modules`。
  - 旧计划中的 `python scripts/run_tests_parallel.py` 仍兼容。Windows 默认用 WSL2（Ubuntu-24.04）和 Windows 专项，补验 WSL 跳过的模块。Linux 始终用原生并行。
  - 遵从用户在 Studio → 设置 → 系统 → 实验功能的选择，AI 不得擅自改开关。用户关闭加速或 WSL2 预检不可用时，仍走同一入口，由工具在测试前选择本机并行。必须显示实际平台和不能使用 WSL2 的原因。工具报错时保留失败信息并排查，禁止换命令或平台重跑来替代失败结果。
  - 本项目的 `pytest`、`unittest` 常见全量发现命令和显式列出全部模块的调用会转到统一入口。无法保留语义的全量参数或组合命令会被拒绝。按名称、文件或筛选条件定向验证仍用原命令。未提交的修改也要覆盖，禁止偷换成旧 HEAD，不能扩大选中的范围。
  - 原生和双平台全量都在公共 Git 目录的 `vibebaton-regression/wsl-runs/` 下保存计划、用例和 `report.json`。保留对应目录供门禁恢复时核验。单独的成功文本、独立报告和多次定向结果都不能签收全量门禁。参见[本机配置干扰案例](LOG.md#20261211-192111-scene-test-hermetic)。
- 并行执行器每个模块单独启动一个进程。以下是本机调度规则。
  - 用 `-j N` 设置总并发，用 `--heavy-jobs N` 限制其中的 Git 密集或时序敏感模块。Windows 默认共 8 路，重型最多 4 路。其他系统默认共 14 路，重型上限跟随 `-j`。
  - 同一公共 Git 目录下的全量任务排队执行，获锁后再读取模块清单。门禁识别到直接调用时先排队，再开始命令计时。经 shell 包装或串联命令时，脚本仍会排队，等待时间计入外层超时。
  - 全量按本机同平台最近 5 轮完整回归中各模块的首跑耗时中位数从长到短派发。没有耗时记录的模块排在其后，先派发基准实测耗时最长的 4 个模块，再按重型、轻型分组，组内按文件大小降序。命令末尾指定模块（如 `test_gates`）可定向运行，跳过全量排队和全量历史写入。
  - 除固定的 Git 密集和时序敏感模块外，若某模块在本机同平台最近 5 轮有完整度量的全量回归中，首跑 Git 调用次数中位数达到 500，也占用重型名额。未采集的轮次不计入。
  - 每次失败都显示原始输出。默认立即重跑整个模块。连续两次失败就暂停派发，等在跑的模块结束后逐个独跑确认。复核通过记 `FLAKY` 并继续，独跑仍失败则提前结束，列出 `NOT RUN`。启动异常直接判失败，零测试不能通过。
  - `--keep-going` 跑完全部模块，轻型模块仍立即复核，重型模块等并行阶段结束后再复核。双平台模式始终采用此策略。每个模块最多跑 3 次，汇总只计最后一次。`--no-retry` 以首跑为准，可与 `--keep-going` 合用。
  - `--metrics-dir <目录>` 每个执行平台写一个 JSONL 文件，记录各次执行、失败用例 ID 和模块进程内 `subprocess.run` 直接调用 Git 的类别、次数与耗时分布。指标不含命令参数、环境或原始输出。分享终端或门禁日志前先检查并脱敏。
  - 用 `unittest` 定向运行单个模块或用例前，先把 `$env:VIBEBATON_DSH_CREDENTIALS` 设成不存在的路径，避免本机的 `~/.dsh/.credentials.yaml` 影响结果。项目入口会自动设置。
- 前端构建：在 `web/` 运行 `npm run build`。若 `node_modules` 是只读共享链接，用 `npm run build -- --configLoader runner`，避免默认配置加载器向链接目标写临时文件。
- 每期验收（最后一个里程碑或终审）运行 `python scripts/size_budget.py`：默认以与 `main` 的分叉点为基准，生产加测试净增不超过 0，不再出现新的超过 1,500 行的生产文件，`web_server.py`、`engine.py` 各净增不超过 200 行。预算只由用户在 RFC 里改，依据见[三方会审决议第六节](docs/design/TRI_REVIEW_DECISIONS_20261218.md)。
