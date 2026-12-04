# Studio Workbench Phase 9 浏览器走查

**RFC 第 19 条通过自动化浏览器走查。** 八组中英、深浅主题和视口组合都走通了草稿整理与专家交叉复核，页面全程零横向溢出。四组桌面走查各用 Tab 经过施工图的全部五条连线，获焦描边均可见。

复验记录 `20261204-134035-p9-m5-edge-focus`，2026-12-04 PST。基线 `99f9a95`，分支 `baton/b2b3ff/ms-m5-r2`。已自测，待用户验收。 [RFC 第 19 条](../.baton/00_RFC.md#verification--acceptance-criteria) · [施工记录](../LOG.md#20261204-134035-p9-m5-edge-focus)

## 走查清单

- [x] 在蓝图页输入低就绪草稿并补齐缺失章节。粘贴文字前缀逐字保留，补章后仍需整理。
- [x] 展开型号选择并开始整理。等待态可见，随后显示只读模型预览，编辑区仍保留采用前的草稿。
- [x] 采用预览稿，就绪评分变为 `100/100`，整理入口收起，下载与恢复仍可用。下载的 UTF-8 字节与预览完全一致，英文 617 字节，中文 569 字节。
- [x] 恢复至采用前的草稿，逐字比较并确认整理入口重新出现。再次采用同一预览，回到就绪状态。每组仅派发一次整理。
- [x] 打开交叉复核确认弹窗，核对三席、型号、综合者、限额和计划调用数 `4 → 7`。桌面按 `Esc`，手机轻触「取消」。开关保持关闭且焦点回到开关。
- [x] 再打开弹窗并确认，开关启用。随后确认启动，HTTP 请求中的 `cross_review_snapshot` 与弹窗一致，采用的 RFC 随请求提交。后端按确认阵容完成三次初审、三次复核和一次综合。
- [x] 打开专家二的节点抽屉。有效质疑 `seat_2-R2` 排在第一，显示复核型号 `gemini-4-carbon` 和 RFC 引文。综合者的裁决另列。仅引用路径的 `seat_2-R1` 显示「代码内容未核实」。另打开综合者节点核对裁决正文。
- [x] 每组核对 17 个步骤，并在浏览器可绘制的每帧采样 `document.documentElement.scrollWidth <= document.documentElement.clientWidth`。八组的最大差值都是 `0 px`。
- [x] 桌面 Tab 经过的表单、弹窗控件、施工节点及全部五条连线均显示可见焦点。连线获焦时显示 `4px` 的主题焦点描边，保留原有虚线样式。

## 结果和截图

八组均退出 `0`。桌面焦点统计为「焦点可见次数 / 观察次数」，包含重复到达。每组桌面的焦点截图拍摄于第三席专家至综合者的连线获焦时。

| 语言 | 主题 | 视口与输入 | 宽度 `scrollWidth / clientWidth`（帧数） | 焦点 | 截图 |
| --- | --- | --- | --- | --- | --- |
| 中文 | 浅色 | 1280×860 键盘 | 1280 / 1280（839） | 128 / 128 | [整理](assets/p9/draft-format-zh-light-1280x860.png) · [确认](assets/p9/cross-confirm-zh-light-1280x860.png) · [抽屉](assets/p9/cross-review-zh-light-1280x860.png) · [连线焦点](assets/p9/canvas-edge-focus-zh-light-1280x860.png) |
| 中文 | 深色 | 1280×860 键盘 | 1280 / 1280（839） | 128 / 128 | [整理](assets/p9/draft-format-zh-dark-1280x860.png) · [确认](assets/p9/cross-confirm-zh-dark-1280x860.png) · [抽屉](assets/p9/cross-review-zh-dark-1280x860.png) · [连线焦点](assets/p9/canvas-edge-focus-zh-dark-1280x860.png) |
| English | 浅色 | 1280×860 键盘 | 1280 / 1280（839） | 128 / 128 | [整理](assets/p9/draft-format-en-light-1280x860.png) · [确认](assets/p9/cross-confirm-en-light-1280x860.png) · [抽屉](assets/p9/cross-review-en-light-1280x860.png) · [连线焦点](assets/p9/canvas-edge-focus-en-light-1280x860.png) |
| English | 深色 | 1280×860 键盘 | 1280 / 1280（834） | 126 / 126 | [整理](assets/p9/draft-format-en-dark-1280x860.png) · [确认](assets/p9/cross-confirm-en-dark-1280x860.png) · [抽屉](assets/p9/cross-review-en-dark-1280x860.png) · [连线焦点](assets/p9/canvas-edge-focus-en-dark-1280x860.png) |
| 中文 | 浅色 | 375×812 触屏 | 375 / 375（820） | 触屏 | [整理](assets/p9/draft-format-zh-light-375x812.png) · [确认](assets/p9/cross-confirm-zh-light-375x812.png) · [抽屉](assets/p9/cross-review-zh-light-375x812.png) |
| 中文 | 深色 | 375×812 触屏 | 375 / 375（809） | 触屏 | [整理](assets/p9/draft-format-zh-dark-375x812.png) · [确认](assets/p9/cross-confirm-zh-dark-375x812.png) · [抽屉](assets/p9/cross-review-zh-dark-375x812.png) |
| English | 浅色 | 375×812 触屏 | 375 / 375（812） | 触屏 | [整理](assets/p9/draft-format-en-light-375x812.png) · [确认](assets/p9/cross-confirm-en-light-375x812.png) · [抽屉](assets/p9/cross-review-en-light-375x812.png) |
| English | 深色 | 375×812 触屏 | 375 / 375（813） | 触屏 | [整理](assets/p9/draft-format-en-dark-375x812.png) · [确认](assets/p9/cross-confirm-en-dark-375x812.png) · [抽屉](assets/p9/cross-review-en-dark-375x812.png) |

## 人工复核

三个「专家 → 综合者」连线及「综合者 → 战术规划」「战术规划 → 最终门禁」均可用 Tab 访问。共用画布在 `:focus-visible` 下沿 SVG 路径绘制 `--ring` 描边，缩放时保持宽度。浅色实测 `rgb(59, 59, 55)`，深色实测 `rgb(211, 210, 204)`，两者均为 `4px`。 [画布样式](../web/src/components/CanvasWorkspace.css)

1. 按下方命令启动调度桩，打开蓝图并粘贴 `server.json` 中的 `draft`。
2. 用 Tab 到「补齐缺失章节」「用模型整理 RFC」「开始整理」「采用」「下载 .md」「恢复原稿」，然后再次「采用」。等待推荐卡出现。
3. 用 Tab 到「交叉复核」，按空格打开弹窗，用 Tab 和 Enter 确认，再用键盘启动施工。等待约 3 秒，直至 `00_PANEL` 完成。
4. 按 Tab 通过五条施工图连线和各节点。连线沿自身路径加深或提亮，移开焦点后恢复原描边。节点边缘显示焦点环。按需用 Chromium 开发者工具检查描边，并用 `document.documentElement.scrollWidth <= document.documentElement.clientWidth` 复查溢出。

```js
const edge = document.activeElement;
const { stroke, strokeWidth, strokeDasharray } = getComputedStyle(edge.querySelector('.react-flow__edge-path'));
({ focusVisible: edge.matches(':focus-visible'), stroke, strokeWidth, strokeDasharray });
```

实机触屏与浏览器原生下载界面待人工复核。在具备触屏的 Windows 设备上启动同一测试装置，以可见的 Chrome 窗口打开回环地址，在设备模式设置 `375×812`，按上面的控件顺序轻触操作。采用后应显示就绪，下载文件应与预览相同，恢复后应显示采用前的草稿，重新采用并启动后应看到专家质疑与综合裁决。本次触屏结果来自 Chromium 模拟，下载验证使用浏览器写出的文件。

## 后续事项

中型项目收到接力推荐后，手动开启「专家小组」会显示三席，交叉复核提示缺少就绪综合者。英文桌面与中文触屏试跑均复现。推荐接口仅在推荐模式为 `panel` 时返回 `panel_synthesizer`。后续应核对手动切换时综合者的就绪校验与阵容快照。当前走查使用六项交付的草稿，工作台据此推荐完整的专家小组。 [推荐逻辑](../src/vibebaton/workflow_recommend.py)

## 复跑命令

从仓库根目录运行。每次测试在独立的隐藏窗口启动 Studio 后端，在临时 Git 仓库中走真实 HTTP、会话和复核引擎。格式整理与复核提供方使用现有测试桩，运行在综合完成处结束。桌面用 DevTools 发送 Tab、Enter、Space 和 Esc。触屏用 DevTools 发送触摸起止事件，并滚动到目标控件，两个视口均用浏览器文本输入事件写入测试草稿。使用 Chrome `158.0.8127.108` 和 Node `24.21.0`。 [浏览器驱动](../tests/browser/p9_walkthrough.mjs) · [测试服务器](../tests/browser/p9_fixture.py)

```powershell
$p9Dist = Join-Path $env:TEMP ('vibebaton-p9-dist-' + [guid]::NewGuid().ToString('N'))
npm.cmd --prefix web run build -- --configLoader runner --outDir $p9Dist
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File tests/browser/p9_run.ps1 -Dist $p9Dist -Locale zh -Theme dark -Viewport 375x812
```

将 `-Locale` 设为 `zh` 或 `en`，`-Theme` 设为 `light` 或 `dark`，`-Viewport` 设为 `1280x860` 或 `375x812`，每组执行一次。Chromium 路径可通过 `P9_CHROME` 指定。受管 Windows 环境的默认 Chrome 渲染进程无法生成画面时，`$env:P9_CHROME_NO_SANDBOX = '1'` 仅用于启动隔离的本地夹具浏览器。各组的 `result.json`、`panel.json` 和服务端日志位于命令打印的临时目录。复验的八组 `result.json` 路径汇总在 `%TEMP%/vibebaton-m5-r2-browser-matrix.json`。

人工复核时可单独启动同一调度桩，换到另一终端或从文件管理器读取打印目录下的 `server.json`。在 Chrome 打开其中的 `origin`，在 Studio 设置语言与主题并复制同一份 `draft`。测试服务器的语言参数与 Studio 当前语言需一致。

```powershell
$env:PYTHONPATH = Join-Path (Get-Location) 'src'
$p9Manual = Join-Path $env:TEMP ('vibebaton-p9-manual-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory $p9Manual | Out-Null
Write-Output $p9Manual
python -B -m tests.browser.p9_fixture $p9Dist $p9Manual zh
```

## 交付核验

- 修复前，新样式契约断言失败，英文浅色桌面走查因五条连线的焦点指示缺失退出 `1`。修复后，样式契约和四组桌面走查通过。
- 生产构建、Node 和 PowerShell 驱动语法检查通过。RFC 整理、交叉复核和 Studio 全栈共七项 Python 定向回归通过。
- 复验新增四张桌面连线焦点截图。整理、确认和抽屉沿用 M5-T2 记录的 24 张截图。28 张 PNG 的尺寸和文档链接均通过核对。回退参考为 `99f9a95`。
