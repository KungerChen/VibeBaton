# Studio 体验优化 71 · 阵容和交叉评审显示型号时跳过逐角色全量排序

## 目标

已在隔离 Chrome 将 12 个角色与 6 位专家的名称、模型、努力程度连续显示，40、800、4000 项压力目录的首次 rank 读取分别 2396、105938、694932 次。teamRows 和 panelistRows 为显示单个型号重复过滤并排序整个目录，专家和阵容编辑工具还重复装配选择器。查表和显示只需要这个型号对当前服务商的第一条有效记录。

## 约束

仅改 GuidedLaunchBar 及其现有两组测试。保留现有导出签名、显示、排序、控件含义、键盘与事件、自动选项、原始模型和外部回调。不得跳过候选、暧昧回落、主动请求或复用旧目录。预算相对 7b3d3716 生产和合计各净增 <=0，使用同职责重复实现和测试合并抵消，不压行、不删断言，不动预算规则。

### 并发与边界

可抽取渲染内或单次调用内共享的查询与选择器。不能仅按模型 ID 取第一个。相同 ID 先查对应提供者中 rank 最小者，同 rank 沿用原先顺序；对应提供者没有时显示首个同 ID 全局项。保留目录换新、跨工具同名、目录没返回、新升级型号和冷却、DSH 渠道与模型编辑。参考 RFC-004 与 CLI-001。避免引入跨调用保留旧结果或整页重构。

## 验收

1. teamRows 与 panelistRows 只展示时不再逐角色分别过滤再排序全目录。保持默认模型、中文英文、DSH、同 ID 多工具与重复 rank、未知型号、验证徽标、努力程度和快速模式结果一致。补可重复的结果及工作量回归。宿主使用真实浏览器对比三种目录规模。
2. 阵容和专家编辑的工具、频道、模型、努力程度等重复逻辑在职责相同时合并，保留各自的默认模型、快速模式、不可选、禁用原因、订阅限制、排序、ID、辅助标签与回调。选项按原 rank 与 id 排序。角色允许工具默认，专家必须有明确模型，不相互传递选项和状态。只做必要查询，用同一目录时避免反复排序。
3. 保持推荐、升级确认、交叉评审确认、行合并、仅本次及发车前快照的一致性，保留实际浏览器入口及旧兼容。现有定向与类型构建、体量同原规则。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 7b3d3716 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
