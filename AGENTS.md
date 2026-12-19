# 项目协作入口

- 现状、运行方式与结构：[README.md](README.md)。
- 现行规范：[.baton/00_RFC.md](.baton/00_RFC.md)，Studio Workbench Phase 31「默认模型机制」：产品线与后继型号纯函数（`model_line` / `successor_of` / `latest_in_line`）、随产品发布默认值按产品线解析、首次使用确认阵容、发车确认卡新型号提醒与后台刷新扫描。使用 VibeBaton 自举运行施工。验收以 RFC 中「Verification & Acceptance Criteria」为准。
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
- 全量回归只在干净的独立工作树里跑，避免主工作区的改动和本机配置影响结果。运行前先为 `web/node_modules` 建好目录联接。参见[本机配置干扰案例](LOG.md#20261211-192111-scene-test-hermetic)和[并发实测记录](LOG.md#20261212-215557-windows-regression-perf)。
- 优先运行 `python scripts/run_tests_parallel.py`，里程碑门禁也直接用这条命令。每个模块单独启动一个进程。
  - 用 `-j N` 设置总并发，用 `--heavy-jobs N` 限制其中的 Git 密集或时序敏感模块。Windows 默认共 8 路，重型最多 4 路。其他系统默认共 14 路，重型上限跟随 `-j`。
  - 同一公共 Git 目录下的全量任务排队执行，获锁后再读取模块清单。门禁识别到直接调用时先排队，再开始命令计时。经 shell 包装或串联命令时，脚本仍会排队，等待时间计入外层超时。
  - 全量按本机同平台最近 5 轮完整回归中各模块的首跑耗时中位数从长到短派发。没有耗时记录的模块排在其后，先派发基准实测耗时最长的 4 个模块，再按重型、轻型分组，组内按文件大小降序。命令末尾指定模块（如 `test_gates`）可定向运行，跳过排队和历史读写。
  - 除固定的 Git 密集和时序敏感模块外，若某模块在本机同平台最近 5 轮有完整度量的全量回归中，首跑 Git 调用次数中位数达到 500，也占用重型名额。未采集的轮次不计入。
  - 每次失败都显示原始输出。默认立即重跑整个模块。连续两次失败就暂停派发，等在跑的模块结束后逐个独跑确认。复核通过记 `FLAKY` 并继续，独跑仍失败则提前结束，列出 `NOT RUN`。启动异常直接判失败，零测试不能通过。
  - `--keep-going` 跑完全部模块，轻型模块仍立即复核，重型模块等并行阶段结束后再复核。每个模块最多跑 3 次，汇总只计最后一次。`--no-retry` 以首跑为准，可与 `--keep-going` 合用。
  - `--metrics-dir <目录>` 每轮写一个 JSONL 文件，记录排队、各次执行、失败用例 ID 和模块进程内 `subprocess.run` 直接调用 Git 的类别、次数与耗时分布。指标不含命令参数、环境或原始输出。分享终端或门禁日志前先检查并脱敏。
- 串行全量可用 `python -m unittest discover -s tests`，需自行错开其他全量任务。串行跑（含单独跑某个模块）前先把 `$env:VIBEBATON_DSH_CREDENTIALS` 设成一个不存在的路径，避免本机的 `~/.dsh/.credentials.yaml` 影响结果；`run_tests_parallel.py` 会自动设置。
- 前端构建：在 `web/` 运行 `npm run build`。若 `node_modules` 是只读共享链接，用 `npm run build -- --configLoader runner`，避免默认配置加载器向链接目标写临时文件。
- 每期验收（最后一个里程碑或终审）运行 `python scripts/size_budget.py`：默认以与 `main` 的分叉点为基准，生产加测试净增不超过 0，不再出现新的超过 1,500 行的生产文件，`web_server.py`、`engine.py` 各净增不超过 200 行。预算只由用户在 RFC 里改，依据见[三方会审决议第六节](docs/design/TRI_REVIEW_DECISIONS_20261218.md)。
