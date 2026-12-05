# Phase 9 九轮 Unslop 审计

<a id="20261204-111809-m5-t1-unslop"></a>

2026-12-04 11:18 PST，M5-T1，RFC 第 18 条。工作树 `baton/b2b3ff/m5-t1` 起于 `ecc702f`。审计覆盖 `RfcStep.css`、`GuidedBrainstormStep.css`、`GuidedLaunchBar.css`、`CrossReviewConfirmModal.css` 和 `PanelTraceSection.css` 对应的界面。状态为已自测，待用户验收。[Phase 9 RFC](../.baton/00_RFC.md#verification--acceptance-criteria)

审计沿用 Studio 的石墨中性色阶、铜色强调和现有线性图标。九轮顺序取自 Damir Sokolovsky（@heydamir）的 Unslop，许可为 CC BY 4.0。[Unslop 九轮规则](https://github.com/heydamir/unslop/blob/main/skills/unslop/SKILL.md)

## 检查结果

| 轮次 | 结果与证据 |
| --- | --- |
| 1. 间距 | 通过。五个样式表的间隔、内外边距、定位偏移和固定高度遵循 4px 网格。修正 Guided 蓝图、节点抽屉和启动卡的 16 处偏差。测试仅允许明确列出的小控件使用 2px 微调，发丝线和焦点环按其自身规格检查。 |
| 2. 颜色 | 通过。抽屉中的提案、复核结论和证据使用中性色，`PanelTraceSection.css` 中绿色与门禁通过令牌为零。五个样式表均通过渐变、彩色阴影、文字阴影和滤镜发光检查。现有卡面阴影沿用 `--shadow-sm`。 |
| 3. 图标 | 通过。检查 Guided 和 wizard 目录下全部 TS、TSX 和 CSS，包含测试文件，表情符号码点为零。确认弹窗使用公共 `Modal` 的线性关闭图标，整理、复核和裁决内容用文字标识。 |
| 4. 文案 | 通过。37 个 Phase 9 消息叶子项中英键位对称，英文是可打印 ASCII 且以大写字母开头。测试对两个语言的模板与整理入口共享文案、已用秒数和 `4 -> 6`、`4 -> 7` 插值做了断言。 |
| 5. 字体 | 通过。五个样式表纳入现有五级字号令牌及 `400/500/600` 字重检查。整理秒数、就绪分数、启动卡计划调用数、弹窗计划调用数和限额均使用 `tabular-nums`。 |
| 6. 布局 | 源码与组件回归通过。整理动作组为平铺换行的文字按钮，查看模板与四个整理入口同序排列。`375px` 媒体规则按源码顺序堆叠动作组和弹窗按钮。整理编辑器有零个主按钮，启动卡与交叉复核弹窗各有一个。 |
| 7. 细节 | 源码与组件回归通过。预览和恢复操作紧随编辑器，采用就绪稿后仍可下载和恢复。启动卡复核入口与抽屉内的复核明细用分隔线组织，调用数和理由为普通文字。 |
| 8. 视觉 | 源码检查通过。待整理草稿、参与型号、计划调用数和复核证据是各界面的主要内容。此次新增区块的渲染分支无插图或装饰图形。 |
| 9. 动效 | 源码与组件回归通过。整理期间的等待状态显示每秒更新的静态文字。五个样式表的动画简写、次数和方向声明均通过无限循环与交替播放检查。 |

## 黄金示例

交叉复核弹窗将可核对的调用数放在一行普通文本中。中英文共享同一个带两个参数的消息接口。样式契约同时验证渲染行绑定了该类，并声明等宽数字。[弹窗组件](../web/src/components/guided/CrossReviewConfirmModal.tsx) · [样式契约](../web/src/styles/tokensContract.test.ts)

```tsx
<p className="cross-review-confirm__calls" data-cross-review-calls="true">
  {copy.plannedCallsChange(plannedCalls(snapshot.seats.length, 0, false), snapshot.planned_calls)}
</p>
```

```css
.cross-review-confirm__calls {
  margin: 0;
  color: var(--text-strong);
  font-size: var(--fs-body);
  font-weight: var(--fw-medium);
  font-variant-numeric: tabular-nums;
  line-height: 1.4;
}
```

## 验证与交接

- 修复前，两份门禁测试共 57 项，其中 6 项按预期失败。三个样式表的网格检查分别发现 6、3、7 处偏差，另三项定位到就绪分数、弹窗限额和启动卡计划调用数缺少等宽数字。修复后 57 项全部通过。
- 在临时副本注入广义布局的 2px 间距、越级字号和字重、禁用特效、绿色令牌、表情符号、第二个主按钮以及不合规英文。门禁按预期失败 7 项，报告定位到对应声明或消息键。
- 相关组件 7 个测试文件共 146 项通过。Studio 全量 115 个测试文件共 1,565 项通过。`npm.cmd --prefix web run typecheck` 通过。生产构建以 `--configLoader runner` 输出到临时目录并通过。
- 本工作树的 `web/node_modules` 是指向主树的只读联接。默认 Vitest 配置加载器创建 `.vite-temp` 时返回 `EPERM`。在原工作树通过 `npm.cmd --prefix web test -- --configLoader runner src/styles/tokensContract.test.ts src/i18n/i18n.test.ts` 跑完同一测试门禁。
- 375px 布局核对依据媒体规则与组件测试。本机无头 Chrome 和 Edge 在 GPU 或渲染进程启动时受阻，内置浏览器工具调用受当前审批策略拒绝。产品流程的双语双主题键盘和触屏走查与截图按第 19 条验收。
- `git diff --check` 通过。差异留在任务工作树供编排器审校，回退基准为 `ecc702f`。
