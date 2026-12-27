# Studio 体验优化 24 · 减少选择文件夹与读取工作区详情的 Git 等待

## 目标

本机隔离切换实测，选择普通项目需串行运行 6 次 Git，约占接口九成时间。工作区信息与运行目录排除分别各需 3 次。用同一套 Git 读取合并查询，普通已有提交的仓库仅需各 1 次，保留特殊目录兼容性与异常处理。

## 约束

限定 web_server._workspace_info 与 git_ops.ensure_runtime_excluded 及两个函数相关测试。沿用安全环境、现有环境隔离、超时和无窗口 Git 封装，不直接读取 .git 内部结构，不读取/更新索引或变更用户文件，不改变启动、分支和默认忽略规则。保留现有接口字段，不使用任何跨请求缓存。参照 GIT-002、SAFE-004。相对 4875b044 生产及合计净增各不得超过 0，消除重复查询与测试准备，不删断言、挤行或改变时限。

### 并发与边界

不要在程序工作目录下解析目标仓库的相对路径。遇到空仓库、分离 HEAD、裸仓库、.git 目录、非仓库、同名标签、子目录、关联工作树、中文路径和 Git 异常，要严格保持检测语义。空根目录前缀是空行，必须保留。正常工作树配置、00_RFC 等文件绝不能被新增排除项匹配。

## 验收

1. 普通本地分支且已提交时 _workspace_info 仅一次有界 Git，is_git_repo/branch/has_commits 与原实现一致。可用 _git(repo,"rev-parse","--is-inside-work-tree","--abbrev-ref","--quiet","--verify","HEAD")，只信明确输出，异常、空仓库及分离 HEAD 等情形留正确的兼容路径。分支是特殊名字、警告或输出不完整不能冒认成功。
2. ensure_runtime_excluded 仍用 _run_git，合并 rev-parse --is-inside-work-tree --git-path info/exclude --show-prefix，先逐行拆分后处理字段，根目录空行不丢。非工作树、空输出、异常不能写入；保留幂等、原有行、前缀和所有运行时排除项。
3. 保留原测试，补可回归的关键分支和减少调用的检查。宿主将真实隔离 Git 核对 11 场景和浏览器切换耗时。回退参考合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 4875b044 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
