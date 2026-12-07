# MyLocalAI 网页端与外发功能 Bug 巡检汇总

- **巡检日期：** 2026-12-03（Asia/Shanghai）
- **工作目录：** `D:\working_space\MyLocalAI`
- **当前分支：** `fix/patrol-report-deepcheck`
- **范围：** 网页端 live 流程、平台巡检/订阅/报告、设置写入、批次/档案隔离、检索和持久化；外部资料话题为 DeepSeek 网页端限额、黄仁勋恢复原职。
- **执行方式：** 由 lead 与多个子代理/共享任务协同；代码只读。测试中的外部 HTTP/LLM 有时使用 stub/mock。用户明确允许 live 操作及真实配额，因此按有界范围从网页触发了一次巡检和一次临时订阅试运行。
- **结论：** 找到多项已由 live UI、隔离数据库/mock 或定向单测证实的问题；另有若干高可信静态风险需要在隔离环境复现。按要求，**没有修复或修改任何项目源文件、测试文件或既有配置**。

> 严重度是巡检分级，不等同 CVSS。`已复现` 表示 live UI 或隔离测试观察到了行为；`静态确认/待隔离复现` 表示代码路径明确，但没有在 live 环境尝试有破坏性或跨档案操作。

## 一、重点结论

1. **高优先级隐私问题：** `raw_input=false` 时，批次材料原文仍无条件写入 `batch_items.raw_text`，且现有到期清理不清该表。另有订阅证据保存绕过 `external_cache` 开关与保留期的复现。
2. **高优先级外发控制问题：** 暂停订阅仍可点“立即运行”；`run-now` API 接受 202 并实际运行。信息源“试运行”在外部处理未授权时仍能发 HTTP 请求。
3. **安全风险：** RSS/page 与文章抓取都先验证初始公网主机，之后允许 HTTP 自动重定向；目标没有逐跳重新验证，潜在 SSRF。部分抓取代码在完整读取响应后才检查大小，不能提供硬内存上限。
4. **实测的网页状态错误：** 巡检完成后，页面仍停留在“巡检仍在进行/超过等待上限”提示，并残留旧报告；切换视图也不恢复，完整页面刷新后才显示新报告。
5. **真实巡检 #22：** 4 个监控词、5 条候选、0 次深查、4 次降级；平台保存了扫描记录和报告。报告 LLM 调用失败（HTTP 504），报告因此只显示代码汇总。用户要求触发的 live 外发操作确已发生。
6. **清理结果：** 临时订阅已删除；临时 profile 已删除；默认 profile 已恢复为 active；隐私与授权设置已恢复到巡检前原值；当前订阅列表为空。巡检 #22、报告及其候选 feed 属于用户明确允许的巡检历史，保留在本地数据库中，平台没有删除接口。

## 二、Bug 清单

### A. 隐私、授权与持久化

#### BUG-01｜批次材料原文绕过 raw-input 保存开关，且未纳入到期清理

- **严重度：高（隐私）｜证据：隔离 SQLite 复现。**
- 上传说明称文件内容上传时只在内存，开始分析时才按原始输入保存策略处理（[materials_api.py:11–12](../src/mylocalai/web/materials_api.py#L11-L12)）。但批次创建将每个 `text` 直接写入 `batch_items.raw_text`（[batches.py:83–106](../src/mylocalai/dossier/batches.py#L83-L106)）；URL 抓取正文也会无条件回填该列（[tools_batch.py:225–230](../src/mylocalai/assistant/tools_batch.py#L225-L230)）。档案的 `purge_expired` 不处理 `batch_items`（[store.py:835–900](../src/mylocalai/dossier/store.py#L835-L900)）。
- **复现证据：** 临时 SQLite 中，偏好 `raw_input=False` 时创建合成批次，查询仍读到 `raw_text="synthetic private batch material"`；调用未来时间的档案过期清理后，原文仍存在。
- **影响：** 用户关闭“保存原始输入”后，批次材料可能仍以明文长期留存在 SQLite；偏好清理目前也不会触及它。

#### BUG-02｜订阅证据保存忽略 external-cache 开关及保留期

- **严重度：高（隐私/数据保留）｜证据：隔离 SQLite 复现。**
- 订阅运行直接调用 `dossiers.store.add_evidence(...)`，不传 `save_external_cache` / `cache_retention_days`（[tools_monitor.py:251–258](../src/mylocalai/assistant/tools_monitor.py#L251-L258)）。`DossierStore.add_evidence` 默认 `save_external_cache=True`、无保留期（[store.py:951–969](../src/mylocalai/dossier/store.py#L951-L969)）。
- **复现证据：** 临时偏好设置 `external_cache=False`、保留期 1 天，stub 搜索返回合成 URL/title/snippet；订阅仍为 `ok`，证据表中保留 snippet，`cache_expires_at=null`。
- **影响：** 订阅结果正文缓存可在用户关闭外部缓存并设置保留期时仍被保存，之后的缓存清理也不会命中。

#### BUG-03｜平台信息源“试运行”在外部处理未授权时仍发请求

- **严重度：高（授权边界）｜证据：隔离 FastAPI + mocked HTTP 复现。**
- `/api/platform/sources/{id}/test` 及 alias 直接进入 `_run_source_test` 并调用 `PatrolSourceProvider.test_source`（[platform_api.py:317–354](../src/mylocalai/web/platform_api.py#L317-L354)）；执行抓取的路径没有调用 `_external_authorized()`（[sources.py:339–370](../src/mylocalai/platform/sources.py#L339-L370)）。
- **复现证据：** 临时 store 中注册合成页面源，偏好 `external_processing_enabled=False` 且无提供方授权；mock `requests.get` 后调用试运行 API，返回 200/`ok=true`，HTTP mock 被调用 1 次。
- **影响：** 用户可能误以为“未授权就不外发”；页面内容实际已经由服务端请求。真实网络未用于复现。

#### BUG-04｜平台 Runner 长期缓存隐私偏好，运行时撤权对 RSS/page 可能不生效

- **严重度：高（授权撤销生效性）｜证据：静态代码路径。**
- `PlatformRunner` 在构造时读取一次 `load_preferences()`（[runner.py:63–76](../src/mylocalai/platform/runner.py#L63-L76)），随后每次 scan 的总授权 gate 使用该快照（[runner.py:219–228](../src/mylocalai/platform/runner.py#L219-L228)）；scheduler 长期复用 Runner。搜索 provider 每次 `discover` 会重新读授权（[sources.py:80–103](../src/mylocalai/platform/sources.py#L80-L103)），但 RSS provider 的抓取本身没有授权检查（[sources.py:137–207](../src/mylocalai/platform/sources.py#L137-L207)），page 来源亦同类。
- **风险场景：** 服务启动时已授权、随后用户撤销授权；Runner 的旧快照仍允许扫描继续进入发现源，RSS/page 源可能继续外发。反向场景（启动时未授权、之后授权）也可能一直被旧快照挡住。
- **复现建议：** 隔离临时偏好文件和 stub provider，复用同一个 scheduler/Runner，在两轮之间翻转授权，核验每个 provider 的 HTTP mock 调用数。

#### BUG-05｜订阅主题作为 claim_excerpt 保存，不随 raw-input 开关关闭

- **严重度：中（隐私语义需确认）｜证据：静态代码路径。**
- 订阅建档时将 `topic` 传给 `claim_excerpt`（[tools_monitor.py:239–243](../src/mylocalai/assistant/tools_monitor.py#L239-L243)），`DossierService.start_dossier` 即使 `raw_input=False` 仍保留 `claim_excerpt` 并用于标题（[service.py:157–173](../src/mylocalai/dossier/service.py#L157-L173)）；档案写入 `claim_excerpt` 的实现见 [store.py:766–792](../src/mylocalai/dossier/store.py#L766-L792)。
- **影响/边界：** 订阅主题本身不是完整原文，产品可能有意将其视为“结果元数据”；但若用户理解 raw-input 开关为“不持久化任何输入文本”，主题仍可能保存，设置文案应明确界定。

#### BUG-06｜关闭/更改隐私设置不会清理既有数据；多类清理没有自动执行点

- **严重度：中（生命周期/可预期性）｜证据：静态代码审计。**
- 隐私 PUT 写入设置并重置 LLM cache，但不清理历史数据（[privacy_api.py:32–45](../src/mylocalai/web/privacy_api.py#L32-L45)）。档案过期清理和平台 feed 清理分别是独立方法（[dossier/store.py:835–901](../src/mylocalai/dossier/store.py#L835-L901)、[platform/store.py:443–451](../src/mylocalai/platform/store.py#L443-L451)），全树检索未发现周期调用点。平台 feed 写入未提供 expiry（[runner.py:381–384](../src/mylocalai/platform/runner.py#L381-L384)），而 schema 允许 expiry 为空（[store.py:320–351](../src/mylocalai/platform/store.py#L320-L351)）。
- 巡检报告与 run summary 还含监控词、候选标题/URL等；scan/report API 只有读取接口，没有删除历史记录的 endpoint（[platform_api.py:364–397](../src/mylocalai/web/platform_api.py#L364-L397)）。
- **影响：** 更改隐私偏好只影响后续写入，不会删除已有副本；若无显式维护流程，报告/feed 可能长期留存。

#### BUG-07｜批次成本摘要与单条档案分析成本可能口径不一致

- **严重度：中（成本账）｜证据：静态代码审计，隔离复现方案已给出。**
- 批次 summary 按 `llm_client` 进程 usage delta 汇总（[tools_batch.py:186–194](../src/mylocalai/assistant/tools_batch.py#L186-L194)、[tools_batch.py:310–348](../src/mylocalai/assistant/tools_batch.py#L310-L348)），但每条档案 `analysis_runs` 仍用 `result.llm_turns` 作 requests，tokens 未同步传入（[tools_batch.py:278–280](../src/mylocalai/assistant/tools_batch.py#L278-L280)）。LangChain Agent 工具轮通过另一条 ChatOpenAI 调用，不在该计数器内（[llm_client.py:719–722](../src/mylocalai/llm/llm_client.py#L719-L722)）。
- **复现建议：** 临时 DB + verify stub 返回 `llm_turns=3`，用 `usage_snapshot` stub 返回 0/0→1/100，比较批次卡 summary 与 `analysis_runs`。

### B. 后台任务、外发及安全

#### BUG-08｜暂停订阅仍可“立即运行”，并实际发起搜索

- **严重度：高（用户认为已暂停但仍外发）｜证据：live UI 及隔离 API 双重复现。**
- UI 明确提示暂停订阅要恢复后才能运行，但“立即运行”仍可点击（[monitor.js:387–399](../src/mylocalai/web/static/monitor.js#L387-L399)）。后端 `subscriptions_run_now` 检查角色和归属后，未检查 `sub.enabled`，直接加入 `_running` 并起线程（[monitor_api.py:222–236](../src/mylocalai/web/monitor_api.py#L222-L236)）。
- **Live 证据：** 临时订阅被暂停后点击“立即运行”，仍启动运行；详情显示订阅 `enabled=false` 但 run `status=ok`。这一条使用了真实授权的 live 搜索路径（结果 0 条）；之后已删除该订阅。隔离 TestClient 用 mocked search 也复现 202 且运行完成。
- **影响：** 暂停被误解为禁止一切运行，实际 run-now 会继续外发。现有测试只测暂停 CRUD 与启用订阅运行，未测暂停后 run-now：[test_monitor.py:292–350](../tests/test_monitor.py#L292-L350)。

#### BUG-09｜新订阅首次 `next_run_at` 立即到期，创建后可很快自动外发

- **严重度：中（产品语义/意外外发，需确认是否预期）｜证据：live UI。**
- 创建订阅时 `next_run_at` 写成创建时间 `now`，不是 `now + frequency_s`（[subscriptions.py:71–92](../src/mylocalai/dossier/subscriptions.py#L71-L92)）；周期 scheduler 每 60 秒检查到期任务（[monitor_api.py:45–48](../src/mylocalai/web/monitor_api.py#L45-L48)、[monitor_api.py:281–318](../src/mylocalai/web/monitor_api.py#L281-L318)）。
- **Live 证据：** 临时订阅创建时间 12:24:20，配置 3600 秒，但首轮在 12:24:48 已运行。创建 UI 随后显示的“下次运行”也是创建时刻附近。
- 若首轮即时巡检是产品设计，应明确提示“创建后立即首跑”；若频率应控制首跑，应推迟 `next_run_at`。

#### BUG-10｜扫描器运行中关闭 enabled，之后仍会周期性扫描

- **严重度：中（外发控制）｜证据：隔离 stub 复现。**
- `_loop` 每次 `wait(interval)` 后重读开关；关闭时 `continue` 回 while 顶部，顶部在重新检查 enabled 前仍会调用 `_run_scan`（[scheduler.py:140–152](../src/mylocalai/platform/scheduler.py#L140-L152)）。不是 busy loop，但约每个 interval 仍会跑一轮；默认 interval 900 秒。默认 enabled=false 只阻止 lifespan 自动启动，手动 `/api/platform/scan` 仍允许（[platform_api.py:83–96](../src/mylocalai/web/platform_api.py#L83-L96)、[platform_api.py:357–361](../src/mylocalai/web/platform_api.py#L357-L361)）。
- **隔离证据：** stub 将规则序列设为启动 true、随后 false，interval 压缩为 0.01 秒，关闭后仍扫描 2 次。
- 现有 `test_rules_reloaded_each_round` 的测试标题与注释声称关后不再扫描，但用 900 秒的 off interval、只等待 0.2 秒，未覆盖一次间隔后的扫描（[test_platform_scheduler.py:97–113](../tests/test_platform_scheduler.py#L97-L113)）。

#### BUG-11｜巡检 check-then-start 非原子；可能重复扫描、重复外发

- **严重度：中｜证据：代码与既有测试。**
- [`trigger_async`](../src/mylocalai/platform/scheduler.py#L87-L97) 先看 `_scan_lock.locked()`，再另起线程；线程到 `_run_scan` 才拿锁。因此极快连续请求可能都返回 `started=true`，之后排队串行各跑一轮。既有测试明确允许第二次 `True`：[test_platform_scheduler.py:178–218](../tests/test_platform_scheduler.py#L178-L218)。
- 单飞锁只限制同一进程同一时刻并发，不是 exactly-once；多 worker 还有进程间状态各自独立的边界。一次巡检本身允许多 query/provider，深查预算不限制搜索请求总数（[runner.py:175–198](../src/mylocalai/platform/runner.py#L175-L198)、[runner.py:238–270](../src/mylocalai/platform/runner.py#L238-L270)）。

#### BUG-12｜信息源抓取重定向未逐跳 SSRF 校验，且大小上限检查太晚

- **严重度：高（潜在 SSRF/资源耗尽）｜证据：实现路径明确；之前通过 mock 验证 `retrieval.search.fetch_article`。**
- 文章抓取先验证初始主机，然后 `requests.get(...allow_redirects=True)`（[search.py:1759–1773](../src/mylocalai/retrieval/search.py#L1759-L1773)）；批次 URL 材料也调用此路径（[tools_batch.py:128–145](../src/mylocalai/assistant/tools_batch.py#L128-L145)）。
- RSS/page 源先检查初始 host 是否公网，再使用 requests 默认重定向；RSS/page 都在取完整 `resp.content` 后才检查大小（[sources.py:182–206](../src/mylocalai/platform/sources.py#L182-L206)、[sources.py:376–410](../src/mylocalai/platform/sources.py#L376-L410)）。
- **风险：** 公网 URL 重定向到 loopback/private 地址时可能绕过初始校验；`stream=True` 不等于限流读取，因为 `.content` 会先完整 materialize。真实内网访问未尝试。

#### BUG-13｜删除订阅不取消已启动 worker；删除 profile 不检查 subscriptions

- **严重度：中｜证据：代码路径与隔离 SQLite 复现。**
- run-now 把订阅快照传入 daemon worker（[monitor_api.py:222–251](../src/mylocalai/web/monitor_api.py#L222-L251)）；delete 只删除数据库订阅，没有 cancel/join（[monitor_api.py:210–219](../src/mylocalai/web/monitor_api.py#L210-L219)）。运行中删除后 worker 仍可用旧快照搜索/写档案；`subscription_runs` 外键会 cascade 删除运行记录（[store.py:299–312](../src/mylocalai/dossier/store.py#L299-L312)）。
- profile 删除只查 sessions/dossiers，不查 subscriptions（[profiles.py:231–252](../src/mylocalai/dossier/profiles.py#L231-L252)），订阅表中的 `profile_id` 无 profile 外键（[store.py:281–297](../src/mylocalai/dossier/store.py#L281-L297)）。
- **隔离证据：** 临时 DB 中创建 profile+subscription 后删除空 profile，subscription 仍 `enabled=true` 且 `profile_id` 指向已删除档案；在默认 profile 列表中不可见。

#### BUG-14｜会话归属查询失败时助手档案工具 fail-open

- **严重度：中（跨工作区读取边界）｜证据：静态路径，尚未以两档案端到端故障注入。**
- `_session_profile` 读取失败时退化 `profile_id=None`、`role=full`（[loop.py:1401–1422](../src/mylocalai/assistant/loop.py#L1401-L1422)）；守卫将 `None` 当作“未注入，跳过检查”并放行（[tools_guard.py:20–42](../src/mylocalai/assistant/tools_guard.py#L20-L42)）。
- 失效场景包括 session/profile DB 暂时不可读；按保护边界应考虑 fail-closed。

### C. 网页 UI 状态、跨工作区与成本

#### BUG-15｜巡检结束后页面保留“仍在运行”提示和旧按钮/报告状态

- **严重度：中｜证据：live UI。**
- 前端轮询超过等待时间会设置超时提示并结束 timer（[platform.js:1154–1175](../src/mylocalai/web/static/platform.js#L1154-L1175)）。本轮扫描 #22 于 12:33:50 完成；此后 API 已返回 `scan_in_progress=false`、新报告 #22，但页面仍显示“巡检仍在进行”、旧报告 #21，并且在未刷新时按钮状态也曾继续显示“巡检中…”。切换视图并回来仍保留 hint；整页刷新后才显示 #22 和空 hint。
- `refreshAll` 更新状态/报告，但没有清理历史 `platformScanHint`（[platform.js:1048–1066](../src/mylocalai/web/static/platform.js#L1048-L1066)）。

#### BUG-16｜跨 profile 草稿残留，可把 A 工作区未提交材料提交到 B

- **严重度：高（工作区隔离）｜证据：静态路径，建议临时 analyst profiles 复现。**
- 批次面板把已解析材料保存在 `state.fileItems`（[batch.js:90–100](../src/mylocalai/web/static/batch.js#L90-L100)、[batch.js:268–290](../src/mylocalai/web/static/batch.js#L268-L290)）。profile 切换处理只停止流、清理详情/进度/错误，没有清空 fileItems 或输入文本（[batch.js:774–781](../src/mylocalai/web/static/batch.js#L774-L781)）；之后会按当前 profile 创建新批次（[batch.js:346–365](../src/mylocalai/web/static/batch.js#L346-L365)、[batch_api.py:218–221](../src/mylocalai/web/batch_api.py#L218-L221)）。
- 现有 profile API 隔离并不能阻止尚在页面内存中的 A 草稿被用户误提交到 B。

#### BUG-17｜迟到的会话/提醒响应可写入新 profile 或新会话视图

- **严重度：中高（跨工作区屏幕级泄露/串会话）｜证据：静态路径，未以延迟代理实测。**
- profile 切换清空视图但不取消 in-flight session fetch（[chat.js:471–481](../src/mylocalai/web/static/chat.js#L471-L481)）；响应到达后直接渲染消息/提醒（[chat.js:528–541](../src/mylocalai/web/static/chat.js#L528-L541)、[chat.js:557–563](../src/mylocalai/web/static/chat.js#L557-L563)）。旧会话较慢响应可能出现在新 profile/会话的消息区。

#### BUG-18｜平台信息流筛选请求乱序覆盖当前筛选

- **严重度：中｜证据：静态路径，未做慢响应代理复现。**
- 每次点筛选都会请求并直接 `renderFeed`，没有 abort 或 generation id；较早的慢响应可覆盖较新的筛选结果（[platform.js:165–175](../src/mylocalai/web/static/platform.js#L165-L175)、[platform.js:1257–1273](../src/mylocalai/web/static/platform.js#L1257-L1273)）。切回平台也会再次 `refreshAll`，未防旧刷新结果覆盖新结果（[platform.js:143–152](../src/mylocalai/web/static/platform.js#L143-L152)）。

#### BUG-19｜零 LLM 热度承诺与整轮对话实现不符，并出现相互矛盾叙述

- **严重度：中（真实配额/输出一致性）｜证据：上一轮 live 对话。**
- `compute_heat` 工具 handler 本身是纯公式且 `cost=0`（[tools_heat.py:106–122](../src/mylocalai/assistant/tools_heat.py#L106-L122)），但回合对有 digest 的工具仍调用 `_narrate` 并记录真实 usage（[loop.py:1900–1924](../src/mylocalai/assistant/loop.py#L1900-L1924)）。README 承诺网页面板“纯公式、零 LLM”（[README.md:257–259](../README.md#L257-L259)）。
- 上一轮 live 面板显示成本 1 次 API/877 tokens；同一回合卡片已显示公式依据和 `as_of`，助手却说没公式权重/时间戳。工具 digest 未包含卡片全部字段（[tools_heat.py:58–70](../src/mylocalai/assistant/tools_heat.py#L58-L70)）。

#### BUG-20｜会话成本累计未计入路由/叙述成本

- **严重度：中（成本透明度）｜证据：代码 + 上一轮 live 会话账目。**
- 每轮 `done.cost` 包含叙述段真实 usage delta（[loop.py:1915–1918](../src/mylocalai/assistant/loop.py#L1915-L1918)），但 `/api/sessions` 与 `/messages` 的会话累计只对 `tool_runs` 求和，不包括路由/叙述成本（[app.py:993–1032](../src/mylocalai/web/app.py#L993-L1032)、[app.py:1080–1094](../src/mylocalai/web/app.py#L1080-L1094)）。侧栏成本可能显著低于各轮成本徽章加总。代码注释说明这是当前口径，但 UI 只显示“成本”，用户不容易知道它不是总量。

#### BUG-21｜会话/批次成本组件口径混合（补充）

- **严重度：中｜证据：静态审计，待隔离 cost snapshot 对拍。**
- batch summary 用 `llm_client` usage delta；档案 `analysis_runs` 使用 `llm_turns` 请求数，tokens 不相同，且 LangChain 工具轮未计入 llm_client usage。代码位置见 [tools_batch.py:186–194](../src/mylocalai/assistant/tools_batch.py#L186-L194)、[tools_batch.py:278–280](../src/mylocalai/assistant/tools_batch.py#L278-L280)。

#### BUG-22｜预警端点失败时 UI 显示“高风险 0 条”

- **严重度：低｜证据：静态路径。**
- warnings 请求失败返回空列表（[platform.js:179–185](../src/mylocalai/web/static/platform.js#L179-L185)），摘要直接用数组长度显示高风险条数（[platform.js:301–328](../src/mylocalai/web/static/platform.js#L301-L328)），无法区分请求失败与真实零预警。

#### BUG-23｜安装引导弹层 aria-modal 但没有 Tab 焦点陷阱

- **严重度：低（可访问性）｜证据：静态审计，未键盘复现。**
- `index.html` 将添加到桌面引导标成 `aria-modal=true`（[index.html:163–175](../src/mylocalai/web/static/index.html#L163-L175)）；安装脚本只处理打开/关闭/焦点初始位置，未提供 Tab trap（[install.js:156–174](../src/mylocalai/web/static/install.js#L156-L174)）。

#### BUG-24｜权威核验目录不包含 NVIDIA 官方域，live 对 NVIDIA 事件无法完成验证

- **严重度：中（功能覆盖）｜证据：live UI + 本地域名分类。**
- 在网页对话中要求核验 NVIDIA 2026-11-23 职务公告时，live 卡片返回 2 条主张、0 条证据、0 次读页，结论是权威证据不足/partial。检查目录分类，`nvidia.com`、`nvidianews.nvidia.com`、`nvidia.cn` 均落为 unverified；sources catalog 目前没有 NVIDIA 锚点（[skills/sources.json](../src/mylocalai/assistant/skills/sources.json)、[authority/pipeline.py:767–806](../src/mylocalai/assistant/skills/authority/pipeline.py#L767-L806)）。
- 这不影响人工用浏览器访问 NVIDIA 原始公告，但表示产品当前不能通过自带的权威核验链路证明这类企业公告。

#### BUG-25｜删除档案会令 enabled subscription 成为不可见 orphan

- **严重度：中｜证据：临时 SQLite 复现。**
- profile 删除逻辑只检查会话与 dossier（[profiles.py:231–252](../src/mylocalai/dossier/profiles.py#L231-L252)）；subscription 表的 `profile_id` 没有 FK 到 profiles（[store.py:281–297](../src/mylocalai/dossier/store.py#L281-L297)）。临时库中 profile 删除后，enabled subscription 仍留存，但其他 profile 的列表不显示。

#### BUG-26｜助手工具的 profile 可见性检查在 session 身份读取失败时 fail-open

- **严重度：中（跨档案访问边界）｜证据：静态路径；未在 live 故障注入。**
- loop 读取会话 profile 失败会降级 `profile_id=None`（[loop.py:1401–1422](../src/mylocalai/assistant/loop.py#L1401-L1422)）；守卫把 `None` 解释为不检查并允许档案访问（[tools_guard.py:20–42](../src/mylocalai/assistant/tools_guard.py#L20-L42)）。在生产 profile 数据故障场景下，这可能绕过跨档案限制。

#### BUG-27｜订阅每轮把 topic 放入 claim_excerpt，raw-input 开关并不隐藏此副本

- **严重度：中低（隐私语义）｜证据：静态路径。**
- 订阅建档将 `topic` 作为 `claim_excerpt` 传入（[tools_monitor.py:239–243](../src/mylocalai/assistant/tools_monitor.py#L239-L243)），而 `start_dossier` 仍保存摘要字段，只是 `raw_input` 关闭时把 `input_text` 置空（[service.py:157–173](../src/mylocalai/dossier/service.py#L157-L173)）。如果产品定义 raw-input 只管完整正文，这是可接受的；若用户认为它控制所有输入副本，则设置说明需澄清。

### D. 本轮真实巡检状态异常细节

扫描 #22 后端最终状态与报告：

- 扫描时间：2026-12-03 12:29:35–12:33:50（Asia/Shanghai）。
- 监控词：已有 4 个（DeepSeek 配额、网页版配额、隔夜茶致癌、自来水异味）。
- 候选 5 条，均为 notice；未深查；4 个 query/source 降级（`evidence_search_status`）。
- 扫描 #22 状态 `completed`；报告 #7 `llm_status=unavailable`，错误为 `InternalServerError: Error code: 504`。report 启用了 LLM 且最多 1 次调用（[rules.py:50–57](../src/mylocalai/platform/rules.py#L50-L57)、[report/pipeline.py:707–755](../src/mylocalai/platform/report/pipeline.py#L707-L755)）。
- live UI 在轮询超时后停留旧 hint/旧报告；后端扫描完成，新报告通过 GET 可见。整页刷新后重新打开平台视图，显示“完成”、按钮可用、报告 #22 正确，证明后端完成而前端旧提示未清。

## 三、既有问题/已有异步状态清单

以下是上一轮已记录的事项，本轮不重复计入“新发现”：批次 SSE 连接错误文案、监测 `last_status=running` 残留、平台 scan 首轮状态竞态、快速双 trigger、切视图后轮询仍跑、run-now 状态窗口、多 worker 限制，以及订阅 run 完成时用陈旧快照恢复用户暂停等。完整清单在[异步状态窗口清单:13–35](../docs/异步状态窗口清单-2026-11-22.md#L13-L35)和[问题复现与建议:42–83](../docs/异步状态窗口清单-2026-11-22.md#L42-L83)。

## 四、话题外部资料核验

- **DeepSeek 网页端限额：** 2026-11-16 报道称 App/网页版长对话、单次输入和每日对话额度收紧；新浪财经转载《新华日报》称单次输入约 4 万字、7 天不活跃长对话不再支持、每日额度触顶提示服务器繁忙，同时指出 DeepSeek 未独立公告限额恢复时间。[新浪财经](https://finance.sina.com.cn/jjxw/2026-11-16/doc-iniyxcif2486045.shtml)、[四川在线/科创板日报](https://focus.scol.com.cn/zgsz/202611/83357600.html)。网页端 live 检索返回相关结果，但夹杂低质量转载/标题；**准确每日次数及截至巡检后的现行政策未确认**。
- **黄仁勋恢复原职：** NVIDIA 官方于 2026-11-23 宣布即日起恢复其总裁、CEO、董事职务；同一公告明确董事会调查仍将继续。[NVIDIA Newsroom](https://nvidianews.nvidia.com/news/nvidia-board-reinstates-jensen-huang-as-president-ceo-and-board-director)、[NVIDIA Investor Relations](https://investor.nvidia.com/news/press-release-details/2026/NVIDIA-Board-Reinstates-Jensen-Huang-as-President-CEO-and-Board-Director/default.aspx)。MyLocalAI 的权威核验链没有成功读取官方页，因此报告这是产品证据覆盖缺口，而不是事实争议。

## 五、验证范围、配额与恢复状态

### 完成的验证

- **Live 浏览器：** Edge headless 实际点击设置、权限保存（只保存原值）、档案创建/切换/删除、监测订阅创建/暂停/run-now/删除、平台页巡检、报告显示。
- **隔离复现：** mock HTTP 的 source-test 授权绕过；临时 SQLite 的批次 raw_text 和订阅 evidence snippet 保存行为；临时 SQLite 的 profile deletion orphan；scheduler 开关切换行为；paused run-now API。
- **单测通过：** `tests.test_monitor` 14 项、`tests.test_platform_api` 29 项、`tests.test_platform_sources` 40 项、`tests.test_platform_scheduler` 22 项、`tests.test_tools_heat + tests.test_chat_action_channel` 23 项、材料上传 5 项、安全 Attention/估算子集 20 项。全量测试此前运行约 37 分钟未完成后停止；本轮只运行上述定向测试。
- 外部搜索 API 曾返回 DeepSeek HTTP 402（余额不足）；本轮平台巡检的报告模型也返回 504。实际总配额/token 消耗无法从 app 的统一账本准确还原，**不报虚假的精确数字**。

### Live 数据与设置的收尾

- 默认 profile `default` 为 active；目前只剩默认 profile。
- 临时订阅已删除；当前订阅列表为空。
- 隐私偏好恢复为测试前读取值：保存 results/raw-input/external-cache 均 true；外部处理仍 enabled；providers 为 `public-search` 与 `new`。
- 真实巡检 #22、报告 #7、新增候选 feed **保留**在本地历史库中；本地 API 没有删除扫描/报告历史的 endpoint。用户要求允许巡检/报告，此历史写入属本轮预期副作用。
- 网页服务仍运行、状态健康；测试用的 headless 浏览器已关闭。
- 当前 Git 分支为 `fix/patrol-report-deepcheck`；`src/`、`tests/`、`scripts/`、根 README 和网站文件没有 diff。报告文档是本次新增的唯一文件。

## 六、建议处理优先级

1. **立即复核隐私边界：** 批次 raw_text、订阅 evidence cache、source-test 授权门、Runner stale consent、RSS/page redirect SSRF。
2. **修复会直接违反用户意图的执行行为：** paused subscription `run-now`、scheduler 热关 enabled 后仍扫描、删除/撤权不取消在途 worker/request。
3. **修复前端实测到的状态/隔离问题：** scan hint 超时后未清、批次草稿跨 profile、迟到消息响应跨 profile、filter refresh 响应乱序。
4. **修复数据生命周期和可审计性：** orphan subscription、缺少 report/feed 清理入口、会话/批次成本口径、zero-LLM 热度快车道。
5. **补齐外部权威源支持与回归测试：** NVIDIA 类企业官方站点核验；关开关跨 interval、暂停后 run-now、无授权 source-test 零 HTTP、raw-input/cache 关闭后的数据库断言。

---

*本报告用于缺陷追踪与后续修复评审；本轮只报告问题，不修改代码。*
