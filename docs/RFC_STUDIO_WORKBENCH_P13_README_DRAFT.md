# Phase 13 Studio 助手 README 草稿

**待用户确认。** 确认 Phase 13 后，将各语言段落加入对应 README 的引导模式与 CLI 注册表一节之后。验收记录见 [L0009](../LOG.md#l0009)。

### 中文草稿 · `README.zh-CN.md`

```markdown
## Studio 助手

在 Studio 任意页面点击右下角的助手按钮，按 **Ctrl+/**（macOS 为 **Cmd+/**），或在命令面板选择**打开/收起助手**。你可以询问 Studio 用法，也可以选中运行或任务，问「这次运行为什么停了，我现在能做什么？」助手以当前工作区的记录作答，指出可核对的任务、检查命令和退出码，并说明缺少的证据。

在**设置 → 助手**（`#/settings/assistant`）选择**默认**、**命令行**或**API 密钥**。默认优先使用通过检测的 HTTP 配置，其次选择就绪的只读命令行。API 通道可复用项目提供方或使用自定义端点。点击**检测**后，Studio 根据实测结果标出**可按需查项目**或**仅依据当前页面**。命令行通道依据当前页面预取的资料回答。面板显示所用模型、档位和数据去向。

助手以只读方式访问项目。对话保存在内存中，可以随时停止生成或开始新对话。较早的对话会在需要时自动整理，展开分隔线可查看原文。助手用量单独记入本机账本，记录调用元数据。没有可用模型时，**离线向导**提供术语搜索、就绪清单和设置入口。
```

### English draft · `README.md`

```markdown
## Studio Assistant

Open the assistant from any Studio page with the button in the lower-right corner, **Ctrl+/** (**Cmd+/** on macOS), or **Open/Close assistant** in the command palette. Ask how to use Studio, or select a run or task and ask, "Why did this run stop, and what can I do now?" The assistant uses records from the current workspace to cite the task, check command, and exit code when available. It also explains what evidence is missing.

Open **Settings**, select **Assistant** (`#/settings/assistant`), and choose **Default**, **CLI**, or **API key**. Default prefers a verified HTTP configuration, then a ready read-only CLI. The API channel can use a project provider or a custom endpoint. Select **Probe** to check the endpoint's capabilities. Studio reports **Can query the project on demand** or **Based on the current page only** from the probe result. The CLI channel answers with records fetched from the current view. The panel shows the model, capability tier, and data destination.

The assistant has read-only access to the project. Conversations stay in memory, and you can stop generation or start a new conversation at any time. Studio tidies earlier turns automatically when needed. Expand the divider to read the original messages. A separate local usage ledger records call metadata. If no model is available, the **Offline guide** offers glossary search, a readiness checklist, and a link to settings.
```
