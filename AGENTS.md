# 项目协作入口

- 当前能力、运行方式与结构见 [README.md](README.md)。
- 目标与验收复用 [.baton/00_RFC.md](.baton/00_RFC.md)（现行：Studio Workbench Phase 11，计划注册时的确定性体检）、[Studio 总体方案书](docs/STUDIO_MASTER_PLAN.md)（后续各期的蓝本）、[路线图](docs/ROADMAP.md) 和 [Guided Lineage 契约](docs/guided2/lineage_contract.md)；历史设计见 [Studio Workbench Phase 10 RFC](docs/RFC_STUDIO_WORKBENCH_P10.md)、[Studio Workbench Phase 9 RFC](docs/RFC_STUDIO_WORKBENCH_P9.md)、[Studio Workbench Phase 8 RFC](docs/RFC_STUDIO_WORKBENCH_P8.md)、[Studio Workbench Phase 7 RFC](docs/RFC_STUDIO_WORKBENCH_P7.md)、[Studio Workbench Phase 6 RFC](docs/RFC_STUDIO_WORKBENCH_P6.md)、[Studio Workbench Phase 5 RFC](docs/RFC_STUDIO_WORKBENCH_P5.md)、[Studio Workbench Phase 4 RFC](docs/RFC_STUDIO_WORKBENCH_P4.md)、[Studio Workbench Phase 3 RFC](docs/RFC_STUDIO_WORKBENCH_P3.md)、[Studio Workbench Phase 2 RFC](docs/RFC_STUDIO_WORKBENCH_P2.md)、[Studio Workbench Phase 1 RFC](docs/RFC_STUDIO_WORKBENCH_P1.md)、[Guided Mode 2.0 RFC](docs/guided2/RFC_GUIDED_MODE_2.md) 和 [阶段 3 RFC](docs/RFC_STAGE3_DRAFT.md)。
- 施工记录先查 [LOG-INDEX.md](LOG-INDEX.md)，再按 ID 查 [LOG.md](LOG.md)。
- Phase 10 的项目默认、单次发车覆盖、运行中放行及挂账回执入口见 [README 审批策略](README.md#approval-policy)。第 15 条的端到端走查使用 [Phase 10 浏览器驱动](tests/browser/p10_walkthrough.mjs)。
- Python 实现在 `src/vibebaton/`，回归测试在 `tests/`，Studio 前端在 `web/`。
- 在仓库根目录验证 Python 前，确保 `PYTHONPATH` 优先指向当前工作树的 `src`。PowerShell 可运行 `$env:PYTHONPATH = Join-Path (Get-Location) 'src'`，然后运行 `python -m unittest discover -s tests`（串行，约 28 分钟）。全量回归优先用 `python scripts/run_tests_parallel.py`：每个测试模块单独开进程并行跑，约 4 分钟；它自己会把 `src` 放到 `PYTHONPATH` 最前；失败的模块会单独重跑一次，重跑通过的记为 FLAKY、不算失败。自举运行的 RFC 写里程碑门禁时也用这条命令。
- 前端构建在 `web/` 运行 `npm run build`。若 `node_modules` 是只读共享链接，可用 `npm run build -- --configLoader runner` 避免默认配置加载器向链接目标写临时文件。
