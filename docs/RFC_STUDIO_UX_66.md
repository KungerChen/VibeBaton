# Studio 体验优化 66 · 长目录名和小窗口下保留检查中的草稿输入与操作

## 目标

在 663×390 CSS 像素、20 px 字体下，长目录会挤掉检查卡片里的草稿和状态。曾只显示 90 px 输入框的 17 px，完成后按钮超出当前视口。为避免与草稿冲突保护交错，本期单独调整这张卡的布局。目标是让用户在检查时可以看清当前目录并立即点击输入、键盘切到下一步。

## 约束

仅限 GuidedWorkbench.tsx 内现有 data-warm-draft 那张卡的纯样式类及 GuidedWorkbench.css 的相关样式。不得改展示条件、状态、事件、同意、检查、保存和路由，不改其他阶段、按钮标签或视窗全局行为。保留原路径 title 和完整短名的可访问文本，不用 JS 测量和媒体监听器。遵循 UI-006 和 TEST-016。相对 8e4306c2 生产与总计净增各 <=0，复用本项目 Tailwind 原子类和选择器，不压行，不增依赖。

### 并发与边界

两种语言、深浅色、20 px 字体及缩放、小高度和极长项目名均要可操作。仅影响包含草稿输入卡的结构，其他工作台与项目检查后未显示草稿时的布局不变。可以复用前一次独立试验的样式思路，提取现有样式规则中的纯布局值成为静态类。

## 验收

1. 663×390、663×466、663×320 下，英文和中文、深浅色、20 px 大字体、长目录都使输入中心可点击，检查中的状态初始可见。保持宽度、4 行 rows、竖向 resize 及溢出滚动。极长名称允许单行省略，完整显示内容及 title 不丢。
2. 键盘从输入到可用主操作，按钮整体可见且能激活，检查结束不抢焦点，已写内容和首次确认不丢。禁止隐藏检查状态、离页保护和全局导航。
3. 保留原有语义和交互回归，类型、构建和体量检查。宿主另测 Chrome 的长目录、375px 窄屏、11 组尺寸语言及深浅色。回退参照合入前 8e4306c2。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 8e4306c2 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
