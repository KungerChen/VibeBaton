# Studio 体验优化 44 · 切换项目时让慢路径和冲突响应各自等待

## 目标

在隔离的 Studio 回环服务里，让旧目录的路径解析停顿 320 毫秒，切到另一项目读取会话也要等 337 毫秒。旧保存的 409 响应卡住时，其他窗口的会话、项目身份、目录和扫描也同时被拦。目标是取消这两处不必要的占锁，慢路径不妨碍另一个目录，慢响应不妨碍其他请求。

## 约束

只调整 _session_lock 的路径求值时机与 _put_guided_session 发送状态和内容的时机，不改变命令、网络协议、配置、锁类型、文件读写、过期修订保护或鉴权，不引入读写锁或缓存。遵循 UI-003、DATA-005。相对 dcb7b8bc 生产和合计净增各 <=0，提炼相邻重复的条件写构造和断言准备，禁挤行、拉长时限、删测试。

### 并发与边界

同一真实路径的别名或多个服务必须共用原本的 RLock。工作区与 generation 的校验、旧会话读取、修订比较、保护判断、保存、保存后读取与冲突快照生成保持同一原子区。冲突仍完全不写，不能在出锁后重读或重建冲突，不能变更错误优先级、草稿、remembered、在线保护或 pending_launch。只将发送响应移至锁外。

## 验收

1. 独立路径解析放在持有全局锁表锁之前。在 A 的路径解析阻塞期间，B 的会话 GET 能先完成。真实同目录并发仍互斥，项目切换和重置不绕过原先的 guard。
2. 409 状态和冲突内容于写锁内决定，释放 config_lock 与会话锁后再发回。慢 409 期间读取同一项目会话、目录、工具或身份都可继续。200 成功和 409 响应内容、状态、请求次数及成功时修订递增完全保持。
3. 用事件或锁探针补确定性回归，旧行为先能重现，不依赖耗时阈值。保留既有双窗口、超长文件、无条件写、在线稿等测试。宿主通过真实本地 HTTP 延迟实验另验一次成功五次冲突、过期 A→B→A 和两种等待。整合前提交可作回退参考。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base dcb7b8bc --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
