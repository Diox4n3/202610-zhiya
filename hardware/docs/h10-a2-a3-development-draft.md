# H10-A2 / A3 预开发（堆叠在 #138 之上）

基线：H09 已批准 `e7a0597`；A1 Draft #138 `a0b9ba5cfa827e5f3cf50e3963b840b819f36be4`。本分支独立，不能绕过 A1 验收或直接合入 main。

## 已编写，未执行集成测试
- A2: 四个候选配对路由（devices.py 尚未注册到主应用），严格体积/JSON/字段校验，Web Cookie/CSRF 复用 _identify（避开可能触发报告任务的 authorized_db），原子签发/领取/撤销/状态查询，独立签发幂等，持久限流，终态清理。限流以滚动 60 秒窗口按数据库串行计数；每来源 10、每家长 5、pending 5 次，服务级 120 次/分钟为**隔离测试候选**，不是已批准生产参数。错 deviceId 不扣目标 pending 次数；错 proof 可取消同设备 pending，剩余 DoS 风险需实测。来源仅取 ASGI peer；必须核对反代可信配置。
- A2: SQLite 触发器在原业务事务内终止相关配对，覆盖版本不可见、会话结束、原 Web session 撤销、角色/归属变化。物理删除由 FK cascade 与原 cleanup 扩展处理。自然过期及24h终态清理在配对事务中结算，A7 补独立定时清理；禁生产恢复前手动启用。触发器时间来自 SQLite UTC；故障、时间边界、并发和旧库迁移均待实际测试。
- A3: 纯 assignment DTO 投影，固定能力全关和最小当前代次收据。必须与实时鉴权在同一快照；A5 提供经验证的媒体句柄回调，无默认假图/任意URL。尚无 assignment 路由。

## 下一步（依赖次序）
A4：在 reading_sessions.save_reading_event 与设备端共享纯合法后继谓词，独立设备 receipts/origins，同一 BEGIN IMMEDIATE 内先鉴权、再查收据、再比较 revision、写事件/修订/来源/收据。Web replay_session_event 及所有可能写 interaction_events 的入口必须检查与设备内部键碰撞，确保泛化 409、无额外写/500；保留 API-013 现有 CHILD 投影，家长侧只可选最小来源提示。不得用 Web Principal 伪装设备。
A5：实际复用 story_media.read_pinned_asset_bytes 的已核验固定快照，独立 HMAC 句柄绑定 pairing generation/session/version/page/arrival；有界 RGB baseline JPEG 转换，首字节前新快照复核。Pillow 依赖/尺寸/源字节/像素/并发/内存及日志限额待核实。
A6：桌面 ReaderPage.vue 和移动 ReaderView.vue 的现有阅读状态机内加扫码/粘贴配对入口、失效提示及被动同步；严禁轮询触发 STARTED/追问/付费。不得独立重写阅读页。
A7：完整真实 schema 新旧库/迁移并发/全量回归、代理可信链、限流、脱敏审计/保留期、恢复/停用操作手册与演练、HTTP 错误 no-store（包括异常和未知设备路由）、设备媒体和实板验收。A2 当前未实现完整审计、读频限额和运维启用/停用入口；不会自动注册路由。A1 若改动，先审查其最终提交，再重基或合并到此分支，处理差异。不得直接使用本分支生产部署，不调用真实供应商，H10-B 保持阻塞。

## 待运行
`python -m pytest -q -c backend/pytest.ini backend/tests/test_device_a1.py backend/tests/test_device_pairing_draft.py`
后端、数据库完整回归，H09 validator，H05 Mock，`git diff --check`。补 HTTP TestClient 显式挂载路由、Cookie/Bearer 混用、严格 JSON、两个独立 SQLite 连接并发、删除/恢复、限流及测试未覆盖的故障注入；本分支无任何测试通过声明。
