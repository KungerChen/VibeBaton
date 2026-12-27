# Studio 体验优化 29 · 变更阵容后保留最新选择，拒绝过时的推荐来源

## 目标

21 的会话改动已隔离版本写入，但推荐可能沿用旧阵容。测试中旧请求先写入 @high，新请求从 @medium 算出正确来源，却被并发同键保护拦住。捕捉到计算时临时换成另一阵容、保存前恢复的交错时，仅比较开始和结束仍会留下错误来源。粘贴和聊天入口合计 21 例 89 项，有 17 项偏差。

## 约束

限 web_server.py 的推荐与来源合并和 test_guided_session_api.py，不改公开 API、版本策略、工具扫描、发车、凭据和会话格式。沿用 DATA-005、UI-003、TEST-009。相对 de3f2e22 生产和合计净增各 <=0，可减少相邻重复的装配和测试准备。不得挤行、调超时或删减既有断言。

### 并发与边界

沿用 config_lock → _session_lock 的顺序。不可把慢推荐、读取目录与探测放进锁，不增加重复读。要区分输入蓝图的普通编辑、影响推荐的有效阵容更改、同一键的更新及不同键的合并。角色来源本身不是阵容。不能只比较会话版本、整个会话或者只比两端。

## 验收

1. 粘贴和聊天共用的来源记录必须核对本轮请求开始时、实际计算使用的会话和最终加锁读取会话的 _recommendation_base_lineup。有效阵容已变时用既有 BRAINSTORM_SESSION_CHANGED 通知重试，不回写过时来源，不额外消耗会话版本，不丢聊天已经保存的蓝图。覆盖请求开始之后才切换、计算后切换、短暂切换后恢复和旧请求先完成。
2. 同一有效阵容里的并发来源仍按 (role,spec) 保留先有变更，明确不同的键仍深合并。保存后的输入、阶段、角色手选和无关字段保持原状。语义相同的阵容不应引发整会话冲突，原有无来源、无设置、修订、跨项目或清空时的处理不变。
3. 新增确定性回归，保留 21 所有测试，包括真实 expected_revision 冲突、未发送草稿、手选来源和不同键。宿主使用离线 HTTP、并发交错和浏览器复测。整合前提交作为回退参照。

```powershell
python scripts/gen_studio_locations.py --check
npm.cmd --prefix web run typecheck
npm.cmd --prefix web test
npm.cmd --prefix web run build -- --configLoader runner
python scripts/size_budget.py --base de3f2e22 --max-net-production 0 --max-net-total 0
python -I -B -X utf8 scripts/run_wsl_regression.py --milestone
```
