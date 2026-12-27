# Studio 体验优化 17 · 一次读取运行内所有节点的模型选择

## 目标

节点模型列表已仅读取选择事件，但每列一个节点就再次解开全部选择。隔离回放 300 个节点和 300 次更新共解码 90300 次；900 个节点和 900 次更新解码 810900 次，响应约 1.84 秒。希望在任务很多、经常切换执行或评审模型时，列表打开和保存后更新仍然顺畅。

## 约束

只处理 node_models 的读取与 /node-models 已有响应，复用原来的事件解码与合法性规则。不得改模型选项、职责分离、写入、锁、配置、表结构、发车、分派、前端或其他功能。基准 17745b82，生产与总行数净增均须 <=0。可合并本功能重复准备与解析，勿挤行、删检查或扩写无关文件。

### 并发与边界

保留 UI-003 和 ENG-013 所要求的工作区及运行归属。按原始迭代顺序，最后一个合法的完整选择为准，任务与里程碑可同名。单节点查询兼容原有迭代器，不得每次读取全局缓存或跨请求保留选择。不得启动真实模型。

## 验收

1. 读取一次列表时，每个 node_model_updated 的 payload 最多解码一次，任务和里程碑均直接查同一请求内的选择表。仅查询本运行指定 kind，任务和里程碑数量增大不得导致二次方的重复读取或扫描。
2. HTTP 完整响应、选项、顺序、编辑权限、字段呈现、清空与覆盖、单节点查询和错误均与原实现一致。仅承认合法 node_kind 与 target_id，未知种类、非对象、畸形 JSON、列表与字典等不可哈希标识必须可跳过。对应类型所需字段缺失和 null 都表示清空，并非保留旧值。错误类型不能覆盖较早合法值。
3. 测试包含合法与无效混排、两个同名节点或可清除项，以及与模型事件数量成正比的读取证明。宿主将对照 2400 个响应、7200 个单节点结果与 5 种错误，另核查 300、900 个节点开销，回退参考合入前提交。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 17745b82 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
