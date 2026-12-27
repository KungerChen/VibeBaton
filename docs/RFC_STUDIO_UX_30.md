# Studio 体验优化 30 · 工具可用状态跟随实际探测路径

## 目标

打开新项目时多个入口会同时探测工具。全量扫描先生成路径键，再探测程序。如果两步之间安装或移除工具，旧扫描可能把可用结果存入缺失路径的键。临时模拟中，安装后重扫、直接强刷和定向刷新都能触发，外部移除程序后仍误报可用。当前版本允许并发请求共享探测，修复时保留此能力。

## 约束

只改 cli_registry 的缓存发布和相关测试。保留已有线程边界及安装、登录、显示、错误、扫描、强刷和失效契约。基准 2569fa00，生产与总行数净增均不得超过 0，复用相同探测和断言准备，不挤行或删除有效断言。禁止真实 CLI、密钥、网络或安装。

### 并发与边界

沿用 UI-011 与 TEST-009。路径以当前扫描实际产出的 drivers 为准，允许原调用拿到探测结果。其他键的工作不能因无效结果而被清空。不能在锁内读文件或执行外部命令，不能让旧请求挂起。

## 验收

1. 全量结果只在实际每项 driver id 与 binary_path 的有序对完全匹配原缓存键、当前请求仍有发布权时写入。键不同就放弃发布，不重定向到另一键，不误清新缓存，正常结束当前条目并叫醒原等待者。
2. 失效、强扫、定向扫穿插以及失败时，继续满足原单次探测、TTL、顺序、新旧结果取舍、错误传递、数据隔离和锁粒度。正常暖读不增加二次探测。不得以删除缓存、降低 TTL 或放宽测试解决。
3. 用事件或现有测试夹具确定性复现路径在取键和探测之间变化，至少覆盖错误结果不会被复用、清理与后续有效暖读。宿主补做三种并发乱序和完整退化对照。回退到本期前的 2569fa00。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base 2569fa00 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
