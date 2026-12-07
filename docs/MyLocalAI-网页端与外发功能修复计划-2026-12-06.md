# MyLocalAI 网页端与外发功能修复计划

- **计划编制日期：** 2026-12-06（Asia/Shanghai）
- **依据报告：** [MyLocalAI-网页端与外发功能Bug巡检汇总-2026-12-03.md](MyLocalAI-网页端与外发功能Bug巡检汇总-2026-12-03.md)
- **工作目录：** `D:\working_space\MyLocalAI`
- **状态：** 待用户审批；本文件只包含计划，**未修改任何项目源码、测试、配置或数据库**
- **审计方式：** 静态代码审计 + 隔离数据库/TestClient/mock 复现 + 既有定向回归测试；经用户授权做了 2 次真实外发验证（一次搜索、一次模型调用）
- **适用约定：** 遵守仓库 [AGENTS.md](../AGENTS.md)：先建修复分支、保留脏工作区、精确 `git add`、改完同步 README、本地与远程一起推进

> 严重度是修复排期参考，不等同 CVSS。`已复现` 指在本轮隔离测试中实际观察到了该行为；`静态确认` 指代码路径明确但未做破坏性/跨档案实测。

---

## 一、目标与验收标准

依据巡检报告制定完整修复方案。报告中的 27 条 BUG 去重后为 23 项独立问题（合并关系见第四节），本轮审计另外发现 12 项报告未覆盖的功能性缺陷（第三节）。

**验收标准：**

1. 关闭保存开关后，不再新增对应的原文、缓存或可反推出材料的副本；
2. 未授权或撤权后，不再开始新的外部请求；已启动任务不继续后续外发；
3. 扫描/订阅/批次的暂停、删除、关闭开关都能真正阻止后续执行；
4. 每次 HTTP 重定向都重新校验目标，响应读取有硬上限；
5. 不同 profile 之间不存在草稿、迟到响应、列表或详情的数据串用；
6. 成本展示口径可解释、可追溯，缺失数据如实标注而不是补造；
7. 前端状态与后端真实状态一致（批次面板、巡检提示、预警计数等）；
8. 上述行为都有隔离测试覆盖，且不消耗真实外部配额。

**范围边界：**

- 不做真实外部搜索/LLM 的回归验证（本轮仅做过 2 次一次性连通性验证）；
- 不追溯改写已完成的历史数据（巡检 #22、报告 #7 等按报告口径保留）；
- 不引入分布式调度、数据库加密或跨进程任务队列（列为后续改进）。

---

## 二、审计与验证摘要（本轮已完成的证据）

### 2.1 定向回归测试（390 项全部通过）

| 批次 | 模块 | 结果 |
| --- | --- | --- |
| 外发/调度 | `test_batch`、`test_monitor`、`test_platform_sources`、`test_platform_api`、`test_platform_scheduler` | 129 项 OK |
| 权限/隐私/成本 | `test_role_allowlists`、`test_profiles`、`test_chat_action_channel`、`test_privacy_lifecycle`、`test_session_store`、`test_cost_accounting` | 105 项 OK |
| 配置/Web/巡检 | `test_models_api`、`test_dossier_api`、`test_website_chat`、`test_external_processing_gate`、`test_privacy_service`、`test_platform_runner` | 156 项 OK |

结论：**现有测试锁定的行为全部仍然成立**，说明第五节新发现的问题要么处在测试盲区，要么被测试显式接受（如 N2 的 fail-open 有专门用例）。

### 2.2 真实外发验证（用户已授权，各一次）

- **搜索：** 直接调用 `So360Provider().search()`，用合成查询词，返回 1 条结果、无错误；
- **模型：** 调用 `llm_client.chat_text()`，`max_tokens=8`、`temperature=0`，当前 active 提供方 `new` 返回 `OK`；
- **副作用：** 未写任何配置文件、未创建数据库记录、未触发平台巡检或订阅。

### 2.3 隔离复现（临时 SQLite + TestClient + mock，不触真实网络）

第五节的 N1–N7 均已在临时库/注入桩中观察到了具体输出，详见各条“复现结果”。

---

## 三、本轮新发现（报告未覆盖）

> 编号 N1–N12 为本计划内部编号，与报告 BUG-01～27 不冲突；与报告条目同源的部分在第四节说明。

### N1｜REST 接口在激活档案读取失败时退化为全库读取（高，已复现）

- **证据：** [`web/app.py:198-208`](../src/mylocalai/web/app.py#L198-L208) `_active_profile_id()` 异常时返回 `None`；[`app.py:1159-1167`](../src/mylocalai/web/app.py#L1159-L1167) 列表把 `None` 传给 store；[`app.py:1170-1177`](../src/mylocalai/web/app.py#L1170-L1177) 详情也只在 `profile_id is not None` 时才拒绝别区档案；同类路径见 [`batch_api.py:83-89`](../src/mylocalai/web/batch_api.py#L83-L89)、[`batch_api.py:252-267`](../src/mylocalai/web/batch_api.py#L252-L267)、[`monitor_api.py:66-71`](../src/mylocalai/web/monitor_api.py#L66-L71)、[`monitor_api.py:135-144`](../src/mylocalai/web/monitor_api.py#L135-L144)；store 侧 `None` = 不添加 WHERE，见 [`session_store.py:119-134`](../src/mylocalai/assistant/session_store.py#L119-L134)、[`dossier/store.py:805-819`](../src/mylocalai/dossier/store.py#L805-L819)。
- **复现结果：** 临时库准备 A 区档案与批次，激活 B 区后 mock 激活态读取抛错，`GET /api/dossiers`、档案详情、`GET /api/batch`、批次详情全部返回了 A 区数据（`foreign_dossier_in_list=True`、`foreign_batch_in_list=True`）。
- **影响：** 档案库不可用属于故障场景，但故障被降级成“跨工作区全量可见”，比直接报错更危险，也违背 profile 隔离承诺。
- **注意：** 报告 BUG-14/26 只覆盖助手工具的 fail-open，不含 REST 端点。

### N2｜面板角色闸读取失败默认 `full`（中高，已复现；有既有测试锁定）

- **证据：** [`batch_api.py:97-116`](../src/mylocalai/web/batch_api.py#L97-L116)、[`monitor_api.py:79-98`](../src/mylocalai/web/monitor_api.py#L79-L98) 读取失败返回 `"full"`；[`profiles.py:270-275`](../src/mylocalai/dossier/profiles.py#L270-L275) `role_of(None)` 也返回 `DEFAULT_ROLE`（= `full`）。
- **复现结果：** 既有用例 [`test_active_role_fail_open`](../tests/test_role_allowlists.py#L485-L493) 明确断言“读不到 → full → 放行”，本轮确认该行为仍在。
- **影响：** 服务故障或旧库状态下，材料批次写入、订阅创建/立即运行等受限能力对任意角色开放。
- **决策：** 用户已确认改为**故障时拒绝**（fail-closed），正常角色配置规则保持不变。

### N3｜隐私偏好更新不刷新已缓存的存储快照（中，已复现）

- **证据：** [`web/app.py:783-802`](../src/mylocalai/web/app.py#L783-L802) 三个 store/service 是进程级单例；[`session_store.py:50-70`](../src/mylocalai/assistant/session_store.py#L50-L70) 与 [`dossier/service.py:131-134`](../src/mylocalai/dossier/service.py#L131-L134) 只在构造时 `load_preferences()`；[`privacy_api.py:32-45`](../src/mylocalai/web/privacy_api.py#L32-L45) 的 PUT 只写文件并重置 LLM 缓存，不重建这些单例。
- **复现结果：** 先以 `raw_input=true` 构造 `SessionStore`，PUT 关闭 raw-input 后新建会话，临时库中标题仍为 `synthetic private title`（磁盘设置已是 `False`）。
- **影响：** 与报告 BUG-04 的 Runner 陈旧快照同类，但作用于 Web 持久化层：开关关闭后仍可能继续落原文，直到进程重启。
- **同类面：** `DossierService`（结果/证据策略）与 `PlatformRunner`（见 BUG-04）需要统一处理。

### N4｜批次并发槽在建批次异常时不释放（中，已复现）

- **证据：** [`batch_api.py:214-229`](../src/mylocalai/web/batch_api.py#L214-L229) 先 `_acquire_slot()` 再 `store.create_batch(...)`，未包在 try 中；释放只发生在 [`_run_worker` 的 finally](../src/mylocalai/web/batch_api.py#L232-L249)。
- **复现结果：** 注入 `create_batch` 抛 `RuntimeError` 连续 2 次后，内部计数停在 2（上限 2），第三次请求直接 503，进程重启前无法再建批次。
- **影响：** 数据库写失败（磁盘满、WAL 冲突、损坏）会永久占用并发名额，材料批次功能整体不可用。

### N5｜`/api/chat` 语义非法 action 会先留下空会话（低～中，已复现）

- **证据：** [`app.py:928-933`](../src/mylocalai/web/app.py#L928-L933) 先创建会话；[`app.py:940-951`](../src/mylocalai/web/app.py#L940-L951) 之后才做 action 语义校验。形状校验确实在会话创建之前（[`app.py:837-852`](../src/mylocalai/web/app.py#L837-L852)），所以现有用例 [`test_bad_shapes_are_400_and_leave_no_session`](../tests/test_chat_action_channel.py#L240-L245) 通过。
- **复现结果：** 合法 message + 未注册 action → HTTP 400，但临时库新增 1 条会话，无消息；标题为空（raw-input 开启时可能保留 message 前 24 字）。
- **影响：** 反复失败请求会累积无用会话；开启原文保存时还会落输入片段。

### N6｜结构化 action 的 Web 预检不带角色，成功响应后才在后台失败（中，已复现）

- **证据：** [`app.py:948-951`](../src/mylocalai/web/app.py#L948-L951) 调 `resolver(action)` 未传 role；[`loop.py:1300-1334`](../src/mylocalai/assistant/loop.py#L1300-L1334) role 缺省为 `None` → 走全局 allowlist；真正按角色校验发生在 [`loop.py:1199-1204`](../src/mylocalai/assistant/loop.py#L1199-L1204)，位于 `handle` 的“永不抛”try 之外，异常被 Web 工作线程兜成 `internal` 错误事件（[`app.py:956-968`](../src/mylocalai/web/app.py#L956-L968)）。
- **复现结果：** 激活 `monitor` 角色档案，提交 `compare_dossiers`（仅 analyst/full）：HTTP 200 + `text/event-stream`，SSE 只有 `event: error`，无 `tool_start`、无 `tool_runs`。
- **影响：** 精确输入通道承诺“要么照办、要么明确报错”，实际变成“先 200 再内部错误”，前端无法给出可用提示；且同样会先建会话（叠加 N5）。

### N7｜删除档案不检查 batches，批次原文成为不可见孤儿（中，已复现）

- **证据：** [`profiles.py:231-252`](../src/mylocalai/dossier/profiles.py#L231-L252) 只检查 `sessions` / `dossiers`；批次表带 `profile_id` 与 `batch_items.raw_text`（[`store.py:240-274`](../src/mylocalai/dossier/store.py#L240-L274) 附近的 v7 迁移），且没有 profile 外键。
- **复现结果：** 建一个只含批次的 profile → 删除成功 → 批次仍在、`raw_text` 仍为 `orphan raw body`，且在其他 profile 下不可见。
- **影响：** 与报告 BUG-13/25（订阅 orphan）同根因，但涉及**明文原文**，隐私后果更直接。

### N8｜前端批次面板引用不存在的共享 SSE reader（高，静态确认）

- **证据：** [`batch.js:70-74`](../src/mylocalai/web/static/batch.js#L70-L74) 从 `window.ChatCards` 取 `cards.readSseStream`，[`batch.js:428`](../src/mylocalai/web/static/batch.js#L428) 直接调用；但 [`cards.js:1970-1978`](../src/mylocalai/web/static/cards.js#L1970-L1978) 的导出对象里没有该属性，全文件也没有定义。`chat.js` 有私有实现（[`chat.js:267`](../src/mylocalai/web/static/chat.js#L267)），签名是 `readSseStream(resp)`，与 batch.js 需要的 `(resp, handlers)` 不同。
- **影响：** 批次 POST 已 202 并开跑，前端却在连接流时抛 `TypeError`，落入“提交失败”分支——列表里能看到批次在跑，用户会以为失败并重复提交。这不是偶发连接错误，是**必然发生**的功能不可用。
- **测试缺口：** [`test_website_chat.py`](../tests/test_website_chat.py) 只锁 `apiPath` 导出；全测试无 `readSseStream` 断言。

### N9｜上传解析响应乱序会覆盖当前所选文件（中，静态确认）

- **证据：** [`batch.js:260-291`](../src/mylocalai/web/static/batch.js#L260-L291)：每次 `change` 独立发请求，请求前置空 `state.fileItems`，响应回来就直接赋值并更新提示，没有请求序号或文件名校验；[`collectItems`](../src/mylocalai/web/static/batch.js#L294-L302) 只读该共享状态。
- **影响：** 先选 A（慢）再选 B（快），界面显示 B、提交的却是 A 的解析结果；与报告 BUG-16（跨 profile 残留）不同，这是同一 profile 内的时序问题。

### N10｜并发会话的成本 delta 使用进程全局计数器，会互相串账（中，静态确认）

- **证据：** 全局计数在 [`llm_client.py:710-739`](../src/mylocalai/llm/llm_client.py#L710-L739)；loop 用“段前/段后”两次全局快照相减（[`loop.py:319-347`](../src/mylocalai/assistant/loop.py#L319-L347)），工具段见 [`loop.py:1764`](../src/mylocalai/assistant/loop.py#L1764)、[`loop.py:1783`](../src/mylocalai/assistant/loop.py#L1783)，落库见 [`loop.py:1936-1940`](../src/mylocalai/assistant/loop.py#L1936-L1940)；每个 Web 回合是独立线程（[`app.py:973`](../src/mylocalai/web/app.py#L973)）。
- **影响：** 两轮对话时间重叠时，同一笔上游请求可能被两段 delta 各计一次，`tool_runs` 与会话汇总失真；报告 BUG-07/20/21 只覆盖“口径不一致/缺项”，未覆盖并发归属错误。

### N11｜provider / model 的 `enabled` 开关不约束实际调用（中，静态确认）

- **证据：** 界面文案声称停用后“不参与分析调用”（[`settings.js:871-875`](../src/mylocalai/web/static/settings.js#L871-L875)）；但注册表覆盖只取 `base_url/model/key_env`，丢弃 `enabled`（[`llm_client.py:156-185`](../src/mylocalai/llm/llm_client.py#L156-L185)）；active 模型解析不校验 `enabled`（[`model_registry.py:1040-1052`](../src/mylocalai/llm/model_registry.py#L1040-L1052)）；`set_active` 也不拒绝已停用的提供方/模型（[`model_registry.py:1341-1369`](../src/mylocalai/llm/model_registry.py#L1341-L1369)）。
- **影响：** 用户以为已停用的提供方仍会被调用、计费；备用链同样不检查开关。

### N12｜删除提供方跨两个文件非原子，凭据会成为孤儿并被复用（中，静态确认）

- **证据：** [`model_registry.py:1205-1217`](../src/mylocalai/llm/model_registry.py#L1205-L1217) 先写 `models.json` 再单独清 `secrets.json`；密钥以 pid 为键，解析时直接读 stored（[`model_registry.py:944-961`](../src/mylocalai/llm/model_registry.py#L944-L961)）。
- **影响：** 第二步失败时接口报 500，但配置已被部分删除；之后用同一 pid 新建指向别处的提供方，会静默复用旧密钥。属于“删除失败但不一致 + 凭据串用”的组合风险。

---

## 四、与巡检报告的合并与去重

| 报告条目 | 处理方式 |
| --- | --- |
| BUG-05 与 BUG-27 | 同一问题（订阅主题写入 `claim_excerpt`），合并为一项 |
| BUG-13 与 BUG-25 | 同一根因（profile 删除不检查 subscriptions），合并；并按 N7 扩展检查 batches |
| BUG-14 与 BUG-26 | 同一路径（助手工具 profile 解析失败 fail-open），合并；REST 侧问题另立 N1 |
| BUG-07 与 BUG-21 | 同一成本口径问题，合并；并发归属问题另立 N10 |
| 其余 19 条 | 独立保留 |

最终范围：**23 项报告问题 + 12 项新发现 = 35 项**，按阶段落地。

---

## 五、已确认的产品决策与实现约束

1. **订阅首跑：** 新建订阅的首次运行时间 = `创建时间 + frequency_s`，不再创建即到期。
2. **raw-input 语义：** 关闭时批次文本、URL 抓取正文、可反推出材料的默认标题都不持久化；分析期间允许在内存中使用。订阅主题等必要短元数据可保留，但设置/帮助文案必须说明它不等同“原文正文”。
3. **既有历史：** 设置变更只影响后续写入，不静默删除已有数据；同时补齐自动到期清理，并提供按类别预览 + 显式清理（返回逐表计数）。
4. **删除有关联订阅的 profile：** 返回 409 并要求先处理订阅/批次；不自动级联删除历史（避免静默丢失）。可另提供显式“连数据一起删”的选项，作为后续改进。
5. **暂停/删除/撤权：** 采用协作取消——阻止后续请求与未提交结果；已经阻塞的同步 HTTP 请求可能要到既有超时后才退出；已完成并提交的结果不回滚。
6. **平台自动扫描开关：** 只控制后台自动调度；手动巡检仍允许，但必须通过实时外部授权校验。
7. **角色读取故障（N2）：** 改为 fail-closed，受限写操作返回 503 并给出可诊断说明；正常角色配置规则不变。
8. **激活档案读取故障（N1）：** 网页 API 改为返回 503（不返回全库数据），并记录可诊断错误。
9. **部署边界：** 继续保持单机单进程保证，不宣称跨 worker exactly-once；全部验证使用 mock/stub，不消耗真实配额。

---

## 六、分阶段修复计划

每一项都写明：**本轮实现后提供的功能**、**后续改进方向**。

### 阶段 0：隐私、授权、外发与数据生命周期

> 对应报告 BUG-01～06、08、12、13/25、14/26；新发现 N1、N2、N3、N7、N11、N12。

#### 0.1 批次原文按隐私策略保存（BUG-01）

- **涉及：** [`dossier/batches.py:83-107`](../src/mylocalai/dossier/batches.py#L83-L107)、[`assistant/tools_batch.py:225-243`](../src/mylocalai/assistant/tools_batch.py#L225-L243)、批次 API 与 `run_batch`。
- **实现功能：** `raw_input=false` 时，文本材料、URL 正文、含材料摘要的默认标题都不落库；运行期用参数/内存态传递给 worker，处理完即弃。详情/历史不暴露被关闭保存的原文。允许保存时写入到期时间，过期清理擦除 `batch_items.raw_text`。
- **后续改进：** 数据库静态加密、密钥轮换/销毁、备份与 WAL 的保留策略、按 profile 独立保留策略。

#### 0.2 订阅证据服从 external-cache 设置（BUG-02、05/27）

- **涉及：** [`assistant/tools_monitor.py:239-258`](../src/mylocalai/assistant/tools_monitor.py#L239-L258)、[`dossier/store.py:951-969`](../src/mylocalai/dossier/store.py#L951-L969)。
- **实现功能：** 证据写入显式传 `external_cache` 开关与保留期；关闭时 snippet 为空，开启时到期可清。主题 `claim_excerpt` 作为短元数据保留，并在设置文案中界定其与原文的区别。
- **后续改进：** 把 URL、标题、摘要、主题拆成可分别控制的细粒度类别。

#### 0.3 偏好更新立即生效 + 只影响后续写入（BUG-06、N3）

- **涉及：** [`web/privacy_api.py:32-45`](../src/mylocalai/web/privacy_api.py#L32-L45)、[`web/app.py:783-802`](../src/mylocalai/web/app.py#L783-L802)、`SessionStore` / `DossierService` / `PlatformRunner` 的偏好读取方式。
- **实现功能：** 偏好读取改为“每次现取或带失效令牌”，隐私 PUT 后立即作用于已缓存的存储与 Runner；新增按类别清理预览/执行 API 与 UI，返回逐表影响数；后台维护任务按 expiry 幂等清理；失败可诊断、下一轮重试。PUT 本身不删除历史。
- **后续改进：** 保留策略审计日志、清理预览的撤销窗口、按 profile 的策略覆盖。

#### 0.4 外部授权实时、fail-closed（BUG-03、04）

- **涉及：** [`web/platform_api.py:317-354`](../src/mylocalai/web/platform_api.py#L317-L354)、[`platform/sources.py:80-103`](../src/mylocalai/platform/sources.py#L80-L103)、[`platform/runner.py:63-76`](../src/mylocalai/platform/runner.py#L63-L76)、[`platform/runner.py:219-228`](../src/mylocalai/platform/runner.py#L219-L228)。
- **实现功能：** 信息源试运行（含 alias）在发请求前校验 provider 授权，未授权零 HTTP；Runner 每轮刷新偏好，实际外发前再次核验；偏好读取异常一律拒绝。
- **后续改进：** 统一的出站请求门 + 按 provider 的授权审计、短时授权、出站策略检查。

#### 0.5 逐跳 SSRF 校验与硬读取上限（BUG-12）

- **涉及：** [`retrieval/search.py:1747-1781`](../src/mylocalai/retrieval/search.py#L1747-L1781)、[`platform/sources.py:182-208`](../src/mylocalai/platform/sources.py#L182-L208)、[`platform/sources.py:376-441`](../src/mylocalai/platform/sources.py#L376-L441)。
- **实现功能：** 禁止自动跟随重定向；逐跳校验 scheme、解析后主机是否为公网、跳转次数上限；流式分块读取，累计到上限立即停止；`Content-Length` 只用于提前拒绝；所有路径（成功/超限/异常/取消）都关闭响应。
- **后续改进：** 出口代理、DNS 解析结果固定、网络层防火墙防 DNS rebinding。

#### 0.6 订阅与批次执行控制（BUG-08、10 相关、13/25、N4、N7）

- **涉及：** [`web/monitor_api.py:210-251`](../src/mylocalai/web/monitor_api.py#L210-L251)、[`dossier/subscriptions.py:71-92`](../src/mylocalai/dossier/subscriptions.py#L71-L92)、[`dossier/profiles.py:231-252`](../src/mylocalai/dossier/profiles.py#L231-L252)、[`web/batch_api.py:214-249`](../src/mylocalai/web/batch_api.py#L214-L249)、[`web/static/monitor.js:387-399`](../src/mylocalai/web/static/monitor.js#L387-L399)。
- **实现功能：**
  - 暂停订阅调用 run-now → 409 且零搜索；
  - 新订阅首跑时间 = `now + frequency_s`；
  - 暂停/删除/撤权可向 worker 发协作取消信号，旧 worker 完成后不再写证据或恢复订阅状态（含“陈旧快照恢复暂停”竞态）；
  - **N4：** `_acquire_slot()` 之后整体包 try/finally，建批次失败即释放名额；
  - **N7：** 删除 profile 前检查 `subscriptions` 与 `batches`（含 `raw_text` 非空的批次），存在即 409 并给出处理指引。
- **后续改进：** 有 lease、取消状态、幂等键的持久任务队列；订阅迁移向导与删除前影响预览。

#### 0.7 身份与角色读取失败 → fail-closed（BUG-14/26、N1、N2）

- **涉及：** [`assistant/loop.py:1401-1422`](../src/mylocalai/assistant/loop.py#L1401-L1422)、[`assistant/tools_guard.py:20-42`](../src/mylocalai/assistant/tools_guard.py#L20-L42)、[`web/app.py:198-208`](../src/mylocalai/web/app.py#L198-L208)、[`web/batch_api.py:97-116`](../src/mylocalai/web/batch_api.py#L97-L116)、[`web/monitor_api.py:79-98`](../src/mylocalai/web/monitor_api.py#L79-L98)。
- **实现功能：**
  - **生产环境**会话归属读取异常/会话不存在 → 跨档案工具拒绝执行并报告安全降级，不把 `profile_id=None` 当通行证；
  - **N1：** 网页 API 的激活档案解析失败 → 503，绝不退化成全库读取；
  - **N2：** 角色读取失败 → 受限写操作拒绝（503），不再默认 `full`；
  - 对明确兼容的旧测试替身保留显式开关，不放宽生产路径。
- **后续改进：** 把 profile 身份封装成不可伪造的会话能力对象，减少隐式上下文依赖。

#### 0.8 配置与凭据一致性（N11、N12）

- **涉及：** [`llm/llm_client.py:96-185`](../src/mylocalai/llm/llm_client.py#L96-L185)、[`llm/model_registry.py:944-961`](../src/mylocalai/llm/model_registry.py#L944-L961)、[`llm/model_registry.py:1040-1069`](../src/mylocalai/llm/model_registry.py#L1040-L1069)、[`llm/model_registry.py:1205-1217`](../src/mylocalai/llm/model_registry.py#L1205-L1217)、[`llm/model_registry.py:1341-1369`](../src/mylocalai/llm/model_registry.py#L1341-L1369)。
- **实现功能：** `enabled=false` 的提供方/模型不参与主链与备用链；`set_active` 拒绝停用的目标并给出中文原因；删除提供方时把两个文件的写入收敛为一个事务性流程（先备份、失败回滚或至少清理残留密钥），失败后不留下可被复用的凭据。
- **后续改进：** 配置写入使用单文件原子快照 + 迁移版本号；密钥存储接入系统凭据库。

### 阶段 1：后台调度、工作区隔离与网页状态

> 对应报告 BUG-09、11、15～18、22、23；新发现 N5、N6、N8、N9。

#### 1.1 调度器开关与单飞（BUG-10、11、09）

- **涉及：** [`platform/scheduler.py:87-152`](../src/mylocalai/platform/scheduler.py#L87-L152)、[`web/platform_api.py:357-361`](../src/mylocalai/web/platform_api.py#L357-L361)。
- **实现功能：** 每轮扫描前重读 `enabled`，关闭后不再周期扫描，重开后按下次检查恢复；手动触发在启动线程前原子占位，重复触发稳定返回 `started=false`；手动巡检在自动开关关闭时仍可用（受实时授权门约束）。
- **后续改进：** 多 worker/多机部署时用数据库锁或分布式调度服务实现跨进程单飞与幂等。

#### 1.2 巡检页面状态一致（BUG-15）

- **涉及：** [`web/static/platform.js:1048-1176`](../src/mylocalai/web/static/platform.js#L1048-L1176)。
- **实现功能：** 完成后刷新状态/扫描记录/报告并清除超时 hint 与按钮 busy 态；超时不是终态，后续刷新或切换视图能恢复到真实后端状态。
- **后续改进：** 服务端推送或扫描事件流，减少轮询延迟并提供恢复游标。

#### 1.3 跨 profile 草稿与迟到响应隔离（BUG-16、17、N9）

- **涉及：** [`web/static/batch.js:774-781`](../src/mylocalai/web/static/batch.js#L774-L781)、[`web/static/chat.js:471-482`](../src/mylocalai/web/static/chat.js#L471-L482)、[`web/static/chat.js:528-563`](../src/mylocalai/web/static/chat.js#L528-L563)。
- **实现功能：** 切换 profile 时清空文本、URL、文件解析结果与 file input；旧 profile 的上传/会话/提醒/列表响应通过 abort 或 generation 校验丢弃；**N9** 给上传加请求序号与文件名身份，只有仍匹配当前所选文件时才写状态。
- **后续改进：** 统一的前端 profile-scoped 请求客户端；切换时提供草稿保存/放弃选项。

#### 1.4 平台筛选刷新防乱序（BUG-18）

- **涉及：** [`web/static/platform.js:165-175`](../src/mylocalai/web/static/platform.js#L165-L175)、[`web/static/platform.js:1257-1273`](../src/mylocalai/web/static/platform.js#L1257-L1273)。
- **实现功能：** 用 generation/abort 只接纳当前筛选、当前视图的最新响应，旧响应不写 DOM 与缓存。
- **后续改进：** 增量加载、ETag、服务端游标分页。

#### 1.5 预警失败与真实零条区分（BUG-22）

- **涉及：** [`web/static/platform.js:179-186`](../src/mylocalai/web/static/platform.js#L179-L186)、[`web/static/platform.js:301-328`](../src/mylocalai/web/static/platform.js#L301-L328)。
- **实现功能：** 请求失败显示“暂不可用/加载失败”，只有成功空响应才显示“高风险 0 条”。
- **后续改进：** 各区域统一为可重试、可诊断的请求状态模型。

#### 1.6 安装引导可访问性（BUG-23）

- **涉及：** [`web/static/install.js:156-197`](../src/mylocalai/web/static/install.js#L156-L197)、[`web/static/index.html:163-175`](../src/mylocalai/web/static/index.html#L163-L175)。
- **实现功能：** 打开时记录触发按钮并移入焦点；Tab/Shift+Tab 限制在弹层内；Esc/遮罩/关闭恢复焦点，不把焦点留在隐藏控件。
- **后续改进：** 全站 `aria-modal` 弹层统一审计 + 自动化键盘测试。

#### 1.7 结构化 action 通道修正（N5、N6）

- **涉及：** [`web/app.py:897-983`](../src/mylocalai/web/app.py#L897-L983)、[`assistant/loop.py:1181-1206`](../src/mylocalai/assistant/loop.py#L1181-L1206)。
- **实现功能：**
  - **N5：** 新会话请求先完成 action 语义校验，再创建会话；失败即 400 且不留空会话；
  - **N6：** Web 预检解析目标会话（或激活档案）的角色并传给 `resolve_action`，受限 action 在发流前 400；worker 侧不再出现“预检通过、执行拒绝”的分叉。
- **后续改进：** 把“解析身份 → 校验 → 执行”抽成单一入口，避免两处口径漂移。

#### 1.8 批次 SSE 消费修复（N8）

- **涉及：** [`web/static/batch.js:70-74,405-437`](../src/mylocalai/web/static/batch.js#L405-L437)、[`web/static/cards.js:1960-1978`](../src/mylocalai/web/static/cards.js#L1960-L1978)。
- **实现功能：** 在 `cards.js` 实现并导出通用 `readSseStream(resp, handlers)`，`chat.js` 与 `batch.js` 共用同一份实现；批次面板恢复“创建 → 流式进度 → 卡片 → 完成”的完整链路。补充静态导出断言 + 浏览器 mock 回归（POST 202、SSE 正常流）。
- **后续改进：** 把 SSE 解析抽成独立小模块并加单元测试（分帧、跨 chunk、事件类型白名单）。

### 阶段 2：成本透明与零 LLM 热度快车道

> 对应报告 BUG-07/21、19、20；新发现 N10。

#### 2.1 成本口径统一且可追溯（BUG-07/21、20、N10）

- **涉及：** [`assistant/loop.py:310-347`](../src/mylocalai/assistant/loop.py#L310-L347)、[`assistant/loop.py:1763-1940`](../src/mylocalai/assistant/loop.py#L1763-L1940)、[`assistant/session_store.py:191-242`](../src/mylocalai/assistant/session_store.py#L191-L242)、[`web/app.py:993-1032`](../src/mylocalai/web/app.py#L993-L1032)、[`assistant/tools_batch.py:186-194,310-348`](../src/mylocalai/assistant/tools_batch.py#L310-L348)、[`llm/llm_client.py:710-750`](../src/mylocalai/llm/llm_client.py#L710-L750)。
- **实现功能：**
  - 持久化每轮 route/tool/narration/summary 的 requests/tokens，左栏与会话 API 汇总轮次成本，不再只累计 `tool_runs`；
  - 每条批次分析写入自己的 `analysis_runs`，批次 summary 与条目之和对拍；
  - 补 LangChain Agent 的 usage 回调，覆盖现有盲区；
  - **N10：** 计量上下文绑定到请求/回合（线程本地累积器），不再用全局快照差，避免并发串账；
  - 计数不可用或旧数据不足时显式标注“不完整/旧口径”，不补造数字。
- **后续改进：** 按 provider/model/币种估算账单、单项明细与趋势图、给调用方统一 usage 元数据接口。

#### 2.2 compute_heat 真正零 LLM（BUG-19）

- **涉及：** [`assistant/tools_heat.py:106-122`](../src/mylocalai/assistant/tools_heat.py#L106-L122)、[`assistant/loop.py:1900-1924`](../src/mylocalai/assistant/loop.py#L1900-L1924)、[README.md](../README.md) 第 257-259 行附近。
- **实现功能：** 结构化热度 action 完成公式与卡片后，用本地模板直接组织回复，不进入 `_narrate`；卡片、digest、回复中的公式依据/参数/`as_of` 一致；整轮 `requests=0, tokens=0`。
- **后续改进：** 把所有“确定性只读结果”纳入可复用的零 LLM 快车道框架。

### 阶段 3：企业官方源覆盖（BUG-24）

- **涉及：** [`assistant/skills/sources.json`](../src/mylocalai/assistant/skills/sources.json)、`config/sources_registry.json`、[`assistant/skills/authority/pipeline.py:280-293`](../src/mylocalai/assistant/skills/authority/pipeline.py#L280-L293)。
- **实现功能：** 新增/校准 `nvidia.com`、`nvidianews.nvidia.com`、`nvidia.cn` 的官方域名、领域（technology / 国际）、材料类型（公告、财报）与 anchor 判定；回归证明官方公告能进入权威核验候选，且目录外来源不会被自动升格。
- **后续改进：** 受控的企业官方源维护流程（域名变更、镜像站/区域站点关系、公告 URL 模式），目录更新不依赖实时联网测试。

---

## 七、智能团队分工（审批后启动）

Lead 负责：确认主线基线并建修复分支、定义 API/schema 交接契约、分派任务、解决跨模块接口、审阅总 diff、README、全量测试/CI 与最终验收。**不把同一核心文件同时交给两个子代理。**

| 子代理 | 负责事项 | 主要文件 / 测试 | 交付验收 |
| --- | --- | --- | --- |
| **隐私与持久化代理** | 批次原文与默认标题保护；expiry 与清理数据层；隐私清理预览/执行 API；批次成本行存储接口；偏好快照失效机制（0.3 数据层） | [`dossier/store.py`](../src/mylocalai/dossier/store.py)、[`dossier/batches.py`](../src/mylocalai/dossier/batches.py)、[`web/privacy_api.py`](../src/mylocalai/web/privacy_api.py)、批次/隐私测试 | raw-input 关闭时库中无材料正文；开启时 expiry 可验证；分类清理幂等且计数准确；契约文档化给依赖代理 |
| **外发安全代理** | 试运行授权门；Runner 动态授权；逐跳 SSRF、硬字节/跳数上限、响应关闭 | [`retrieval/search.py`](../src/mylocalai/retrieval/search.py)、[`platform/sources.py`](../src/mylocalai/platform/sources.py)、[`platform/runner.py`](../src/mylocalai/platform/runner.py)、[`web/platform_api.py`](../src/mylocalai/web/platform_api.py)（source-test 路由） | 未授权时 HTTP mock 调用数为 0；私网重定向拒绝；超限及时终止；偏好翻转立即影响下一请求 |
| **订阅与身份边界代理** | paused run-now、首次调度时间、协作取消与陈旧快照；删除 profile 前检查订阅；N7 批次检查；N1/N2 fail-closed；助手工具 fail-closed | [`web/monitor_api.py`](../src/mylocalai/web/monitor_api.py)、[`dossier/subscriptions.py`](../src/mylocalai/dossier/subscriptions.py)、[`assistant/tools_monitor.py`](../src/mylocalai/assistant/tools_monitor.py)、[`dossier/profiles.py`](../src/mylocalai/dossier/profiles.py)、[`web/app.py`](../src/mylocalai/web/app.py)（scope 辅助）、[`assistant/tools_guard.py`](../src/mylocalai/assistant/tools_guard.py) | 暂停后 409 且零外发；worker 取消后无新请求/写入；用户暂停不被旧快照恢复；有关联订阅或批次时删除 profile 为 409；解析失败时 503 且不返回跨区数据 |
| **调度器代理** | 自动 enabled 开关边界；触发单飞原子占位；保留“手动仍可用” | [`platform/scheduler.py`](../src/mylocalai/platform/scheduler.py)、调度器测试 | 关闭后跨一个 interval 扫描数不再增长；并发触发布只有一个成功；记录多 worker 限制 |
| **网页状态与工作区代理** | 巡检 hint 清理；profile 草稿/迟到响应；**N9 上传序号**；筛选防乱序；预警失败态；安装弹层焦点；订阅 UI 暂停态 | [`web/static/platform.js`](../src/mylocalai/web/static/platform.js)、[`web/static/batch.js`](../src/mylocalai/web/static/batch.js)、[`web/static/chat.js`](../src/mylocalai/web/static/chat.js)、[`web/static/monitor.js`](../src/mylocalai/web/static/monitor.js)、[`web/static/install.js`](../src/mylocalai/web/static/install.js)、[`web/static/index.html`](../src/mylocalai/web/static/index.html) | 迟到响应/切换工作区不串数据；失败与空态区分；Tab 焦点不逃逸；超时后能恢复 |
| **前端 SSE 与 action 协议代理** | **N8** 共用 `readSseStream`；**N5/N6** action 先校验后建会话、预检带角色 | [`web/static/cards.js`](../src/mylocalai/web/static/cards.js)、[`web/static/batch.js`](../src/mylocalai/web/static/batch.js)、[`web/app.py`](../src/mylocalai/web/app.py)（chat 端点）、[`assistant/loop.py`](../src/mylocalai/assistant/loop.py)（resolve_action 签名） | 批次面板端到端可用（mock SSE）；受限 action 返回 400 而不是 200+error；失败请求不留会话 |
| **助手成本代理** | 每轮 usage 记录与会话汇总；**N10** 请求级计量；LangChain 回调；compute_heat 零 LLM | [`assistant/loop.py`](../src/mylocalai/assistant/loop.py)、[`assistant/session_store.py`](../src/mylocalai/assistant/session_store.py)、[`assistant/tools_heat.py`](../src/mylocalai/assistant/tools_heat.py)、[`web/app.py`](../src/mylocalai/web/app.py)（汇总端点）、[`assistant/tools_batch.py`](../src/mylocalai/assistant/tools_batch.py) | 同会话轮成本与可归属 usage 一致；并发两回合不串账；compute_heat 整轮 LLM 调用数为 0 |
| **权威源目录代理** | NVIDIA 官方域目录项与 anchor/tier/候选链路 | [`assistant/skills/sources.json`](../src/mylocalai/assistant/skills/sources.json)、source registry、authority 测试 | 三个域名分类与 anchor 有离线断言；源失效时正常降级，不虚构证据 |
| **配置一致性代理** | **N11/N12**：enabled 生效、set_active 校验、删除提供方原子化 | [`llm/llm_client.py`](../src/mylocalai/llm/llm_client.py)、[`llm/model_registry.py`](../src/mylocalai/llm/model_registry.py)、模型 API 测试 | 停用提供方零调用；删除失败不残留可复用凭据；重建同 ID 不复用旧密钥 |

**协作顺序：** Lead 先明确隐私/成本 storage API 与 migration 约定；数据层代理完成契约后，助手成本代理接线。文件边界清晰的安全、订阅、调度、前端、配置、权威源任务可并行。子代理不提交、不合并主线、不改无关文件。

---

## 八、接口、数据与文档影响

- **新增/变更 API：**
  - 隐私清理：预览 + 执行（按 `raw_input` / `external_cache` / `results` 分类，返回逐表计数）；
  - 平台/批次过期列与清理接口；
  - 会话轮次成本结构与汇总口径；
  - 可能新增 profile 删除的影响预览接口。
- **状态码语义变化：**
  - 暂停订阅 run-now → 409（已有报告口径，需落实）；
  - 有关联订阅/批次的 profile 删除 → 409；
  - 激活档案或角色读取失败 → 503，不再返回全库数据或默认 full；
  - 受限 action → 400（不再是 200 + `internal`）。
- **数据迁移：** 只追加迁移版本，不改写已发布 migration，不删除用户数据；过期清理只清理到期的行，不物理删除数据库/WAL 文件。
- **文档：** 行为与接口变化必须同步根 [README.md](../README.md) 的隐私、订阅/平台、成本、算热度章节；检查子级 README 与 `docs/` 中引用旧行为的说明。

---

## 九、测试与验收清单

### 9.1 隔离回归（必须新增）

| 类别 | 断言要点 |
| --- | --- |
| 隐私 | `raw_input=false` 下批次文本、URL 正文、默认标题不落库；到期后 `batch_items.raw_text` 被清；`external_cache=false`/到期后 snippet 被清；分类清理幂等、计数准确、不触碰未到期数据 |
| 授权 | 未授权 source-test 的 HTTP mock 调用数为 0；同一 Runner 运行期间翻转授权阻止后续请求；偏好读取异常 fail-closed |
| SSRF | mock 重定向到 loopback/private/保留地址被拒；跳数上限生效；分块超限立即停止且响应关闭 |
| 身份/角色 | 激活档案解析失败 → 503 且无跨区数据；角色解析失败 → 受限写 503；助手工具解析失败 → 拒绝 |
| 任务生命周期 | 暂停 run-now → 409/零搜索；首跑时间 = now + frequency；取消后无新增请求/持久化；暂停中任务不能把订阅恢复为 enabled；删除含订阅/批次的 profile → 409；建批次异常后并发名额归还 |
| 调度 | `enabled` true→false 跨 interval 不再扫描；重复触发只有一个成功 |
| 前端 | 批次面板 mock SSE 端到端可用；切 profile 清空草稿并丢弃迟到响应；上传乱序不覆盖；旧 filter 不覆盖新筛选；warnings 失败不显示 0；安装弹层 Tab/Shift+Tab/Esc 回归；巡检完成清 hint |
| action 通道 | 受限 action → 400；未知/写/坏参数 → 400 且**不新增会话** |
| 成本 | stub usage + callback 下每轮/每条批次/会话汇总对拍；并发两回合不串账；旧数据标注不完整 |
| 热度 | compute_heat 整轮 LLM 调用数为 0，回复与卡片字段一致 |
| 配置 | 停用 provider/model 零调用；删除提供方失败后无残留凭据；同 ID 重建不复用旧密钥 |
| 权威源 | NVIDIA 三域 anchor/分类/候选路径离线通过 |

### 9.2 执行顺序

1. 新增定向测试 + 关联既有模块（`test_privacy_lifecycle`、`test_dossier_retention_schema`、`test_batch`、`test_monitor`、`test_platform_sources`、`test_platform_api`、`test_platform_scheduler`、`test_profiles`、`test_assistant_loop`、`test_chat_action_channel`、`test_role_allowlists`、`test_cost_accounting`、`test_authority_pipeline`、`test_models_api`）；
2. 全量 `unittest discover`；
3. `scripts/ci.cmd`（compileall + unittest + mock 闸门）；
4. 前端改动按 `my_website/start.bat` 起服务实际查看页面，并刷新已有 GUI 核验；
5. 全程不触发真实外部配额。

---

## 十、风险、边界与回滚

- **迁移风险：** 新增列/表只追加；上线前备份 `data/dossier.db`（本地资产，不入库）。
- **行为变化风险：** fail-closed 会让“档案库故障”直接表现为 503，需要前端给出可重试提示；计划中一并修改错误文案。
- **清理不可逆：** 显式清理入口必须二次确认并显示影响数量；偏好 PUT 本身永不删除历史。
- **性能：** 每轮成本持久化与清理任务需走批量 SQL，避免逐条写放大。
- **回滚：** 每个阶段独立提交，可按阶段回退；数据迁移不回滚（只前进）。
- **不做：** 分布式 exactly-once、数据库加密、历史数据追溯改写。

---

## 十一、执行前置（审批后按序执行）

1. 核对 `git status` / `git branch --show-current` / `git worktree list`，确认工作区现状（当前长期存在大量未提交文件，禁止任何清理命令）；
2. 按 [AGENTS.md](../AGENTS.md) 从本地 `master`（存在则用）否则 `origin/HEAD` 建缺陷修复分支，命名如 `fix/web-outbound-audit-2026-12`；
3. 只 `git add` 本次任务涉及的文件，不用 `git add -A`；
4. 每个阶段完成后跑对应定向测试；全部完成后跑全量 unittest 与 `scripts/ci.cmd`；
5. 同步更新 README 与相关子文档；
6. 精确提交、推送分支；用户未要求合并不自动合并主线；
7. 最终报告：逐项说明实现功能、测试结果、未覆盖项、后续改进建议，以及分支名与 commit。

---

## 附录：BUG → 阶段映射

| BUG | 阶段/小节 | BUG | 阶段/小节 |
| --- | --- | --- | --- |
| 01 | 0.1 | 14/26 | 0.7 |
| 02 | 0.2 | 15 | 1.2 |
| 03 | 0.4 | 16 | 1.3 |
| 04 | 0.3、0.4 | 17 | 1.3 |
| 05/27 | 0.2 | 18 | 1.4 |
| 06 | 0.3 | 19 | 2.2 |
| 07/21 | 2.1 | 20 | 2.1 |
| 08 | 0.6 | 22 | 1.5 |
| 09 | 1.1 | 23 | 1.6 |
| 10 | 1.1 | 24 | 阶段 3 |
| 11 | 1.1 | 25/13 | 0.6 |
| 12 | 0.5 | — | — |

| 新发现 | 阶段/小节 | 新发现 | 阶段/小节 |
| --- | --- | --- | --- |
| N1 | 0.7 | N7 | 0.6 |
| N2 | 0.7 | N8 | 1.8 |
| N3 | 0.3 | N9 | 1.3 |
| N4 | 0.6 | N10 | 2.1 |
| N5 | 1.7 | N11 | 0.8 |
| N6 | 1.7 | N12 | 0.8 |

---

*本文件为修复计划。审批通过后再开始修改代码；在此之前不产生任何源码或配置改动。*
