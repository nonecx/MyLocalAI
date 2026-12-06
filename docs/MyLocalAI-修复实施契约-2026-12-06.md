# MyLocalAI 修复实施契约（Lead 定义）

- **日期：** 2026-12-06（Asia/Shanghai）
- **依据计划：** [MyLocalAI-网页端与外发功能修复计划-2026-12-06.md](MyLocalAI-网页端与外发功能修复计划-2026-12-06.md)
- **工作分支：** `fix/web-outbound-audit-2026-12`（基线 `origin/agent-claim-checking-v02` = `4c4b7f0`）
- **读者：** 本轮并行子代理 + 后续维护者

> 子代理纪律：不 `git commit`、不切分支、不改范围外文件、不跑全量测试（只跑定向）、不改 README（Lead 统一改）、不新增第三方依赖、不触发真实外网/LLM 配额。

---

## 0. 通用纪律

1. 现有测试断言与本计划产品决策冲突时（fail-open→fail-closed、订阅首跑时间、paused run-now 409 等），**按计划改行为并同步改测试**，在测试注释里写一行依据（引用计划小节号）。
2. 每项改动必须配隔离测试：临时 SQLite（`tempfile`）+ `TestClient` + mock（`httpx`/monkeypatch），绝不真实联网。
3. 公开函数签名尽量只增不改；必须改的写在交付报告里。
4. 数据迁移只追加新版本，不改写已发布 migration，不删除用户数据。
5. 中文文案与现有风格一致（`detail` 中文可诊断），既有测试锁定的状态码不要顺手改。

---

## 1. 隐私偏好新鲜度（N3 / BUG-06）——已在主线落地

`src/mylocalai/core/privacy.py` 已新增，子代理直接使用：

```python
from mylocalai.core.privacy import current_preferences, invalidate_preferences_cache

current_preferences(path=None) -> PrivacyPreferences
    # 按文件签名（mtime_ns/size）缓存；文件变更或显式失效即重读；
    # 损坏/缺失语义与 load_preferences 完全一致（fail-closed 默认值）。
invalidate_preferences_cache(path=None) -> None
    # save_preferences() 写入成功后已自动失效，通常不用手动调。
```

规则：长生命周期对象（`SessionStore` / `DossierService` / `PlatformRunner` / 其他把偏好存进 `self._privacy` 的类）构造参数 `privacy=` 继续表示**调用方显式注入的快照或测试替身**（传入即恒用注入值）；**未传时，每个读写决策点现取**，不得只在 `__init__` 读一次：

```python
self._privacy_override = privacy
def _current_privacy(self) -> PrivacyPreferences:
    return self._privacy_override or current_preferences()
```

## 2. 状态码与 fail-closed 语义（前后端共同口径）

| 场景 | 新语义 |
| --- | --- |
| 激活档案解析失败（库异常/不可读） | **503**，detail 中文可诊断；绝不退化成全库/跨区读取。健康库确实无激活档案时仍返回 `None`（不过滤）。 |
| 角色解析失败 | 受限写操作 **503**；只读可降级但不授予 `full`。 |
| 删除有关联 `subscriptions` 或 `batches` 的 profile | **409** + 处理指引（不级联删历史）。 |
| paused / 已取消订阅 run-now | **409**，零外发。 |
| 受限 / 非法结构化 action | **400**，且**不得新建会话**。 |
| 外部处理未授权 | 零 HTTP 调用（mock 计数必须为 0）。 |
| 偏好读取异常 | 一律拒绝（fail-closed），不得默认放行。 |

## 3. 隐私清理 API（A 实现；G1 接 UI）

- `GET /api/privacy/cleanup/preview` → 200
  ```json
  {"as_of":"<iso>","dry_run":true,
   "tables":[{"table":"batch_items","column":"raw_text","category":"raw_input",
              "expired_rows":3,"total_rows":5}],
   "totals":{"raw_input":3,"external_cache":1,"results":2}}
  ```
- `POST /api/privacy/cleanup`，body `{"categories": ["raw_input","external_cache","results"] | null, "dry_run": false}`
  → 同结构 + `"removed": {"batch_items": 2, "...": 0}`。
- 只清**已到期**行；预览不改数据；执行幂等（第二次全 0）；不物理删除库/WAL；旧库缺表/缺列优雅跳过（不 500）。
- 类别 → 表/列（以现有 schema 为准，缺失的按实际表名补）：
  - `raw_input`：`dossiers.input_text`、`messages.content`、`sessions.title`、`tool_runs.args`、**`batch_items.raw_text`（本轮新增覆盖）**；
  - `external_cache`：`evidence_entries.snippet`；
  - `results`：`dossiers` 结果行（级联）、`messages`/`tool_runs` 的结果列。
- `PUT /api/privacy/preferences` 永不删历史，只改后续写入策略（并依赖第 1 节自动生效）。

## 4. 成本契约（A 存储 / B 记账 / Lead 汇入 app.py）

- **E 在 `llm/llm_client.py` 实现**（B 消费）：
  ```python
  usage_mark() -> int            # 当前线程累积器快照
  usage_since(mark) -> {"requests": int, "tokens": int}
  usage_reset() -> None
  ```
  线程本地累积，并发两个回合互不串账（禁用进程全局快照差）。
- **A 在 `assistant/session_store.py` 实现**：
  ```python
  SessionStore.record_turn_cost(session_id, turn_id, segments, complete: bool) -> None
      # segments: {"route"|"tool"|"narration"|"summary": {"requests": int, "tokens": int}}
  SessionStore.session_cost(session_id) -> {"requests","tokens","complete": bool,
                                            "turns": [{"turn_id", "segments": {...}}]}
  ```
  旧数据缺列时 `complete=false`，前端/接口显式标注“旧口径/不完整”，不补造数字。
- **A 批次**：每条条目分析写入自己的 `analysis_runs`（requests/tokens）；批次 summary 与条目之和可对拍。
- **B compute_heat**：结构化热度 action 整轮 `requests=0, tokens=0`，不进 `_narrate`，卡片/digest/回复的公式依据、参数、`as_of` 一致。

## 5. 前端 SSE 契约（G2）

- `window.ChatCards.readSseStream(resp, handlers)`，`handlers = {事件名: fn(data)}`，另支持可选 `_frame` / `_error`；返回 Promise；正常结束与异常都必须终止。
- 实现只放 `cards.js` 一份；`chat.js` 与 `batch.js` 都改用它（chat.js 的 `SSE_HANDLERS` 映射保留为 dispatcher）。
- 批次面板恢复“创建 → 流式进度 → 卡片 → 完成”完整链路。

## 6. 身份 / 角色 fail-closed（D 主实现，B 配合助手侧）

- web：`app.py` / `batch_api.py` / `monitor_api.py` 三处 `_active_profile_id()` 失败即抛 `HTTPException(503)`；角色读取失败 → `_active_role()` 抛 503。
- `dossier/profiles.py`：`role_of(None)` 返回 `""`（未知）；新增 `require_role_of(profile_id)`（解析失败抛 `ValueError`）；allowlist 对未知角色一律拒绝；`DEFAULT_ROLE` 只用于新建 profile 的默认角色。
- 助手侧：生产路径会话归属解析异常 / 会话不存在 → 跨档案工具拒绝执行并发安全降级提示，不把 `profile_id=None` 当通行证。旧测试替身如必须兼容，用**显式开关**（仅测试注入），不放宽生产路径。

## 7. 授权与 SSRF（C）

- 平台 source-test（含 alias）：发请求前校验 provider 授权，未授权零 HTTP。
- `PlatformRunner` 每轮刷新偏好，实际外发前再次核验；偏好读取异常一律拒绝。
- 逐跳：`allow_redirects=False`；每跳校验 scheme ∈ {http,https} 且解析后主机为公网（拒 loopback / private / link-local / reserved / multicast / 0.0.0.0 / IPv6 等价段）；跳数 ≤ 3；流式分块读取累计到硬上限立即停止；`Content-Length` 只用于提前拒绝；成功/超限/异常/取消所有路径 finally 关闭响应。

## 8. 调度 / 订阅 / 批次生命周期（C / D）

- `platform/scheduler.py`：每轮扫描前重读 `enabled`；手动触发在起线程前原子占位，重复触发稳定 `started=false`；自动开关关闭时手动巡检仍可用（受实时授权门约束）。
- `dossier/subscriptions.py`：新建订阅首跑时间 = `created_at + frequency_s`；暂停/删除/撤权发协作取消信号；worker 完成后不再写证据、不恢复订阅状态（含“陈旧快照恢复暂停”竞态）；`monitor_api` 对 paused 订阅 run-now 返回 409。
- `web/batch_api.py`：`_acquire_slot()` 之后的建批次/启动流程整体包 `try/finally`，建批次异常即释放名额。

## 9. 配置一致性（E）

- `enabled=false` 的 provider/model 不参与主链与备用链；`set_active` 拒绝停用目标并给中文原因（400）。
- 删除 provider：`models.json` 与 `secrets.json` 收敛为可回滚流程（先备份双文件 → 写 → 任一步失败还原或至少清理残留密钥）；失败后不留可复用凭据；同 pid 重建不复用旧密钥。

## 10. 权威源目录（F）

- `assistant/skills/sources.json` + 域目录：新增/校准 `nvidia.com`、`nvidianews.nvidia.com`、`nvidia.cn` 的官方域名、领域（technology / 国际）、材料类型（公告、财报）与 anchor 判定。
- 回归：官方公告能进入权威核验候选；目录外来源不得被自动升格。离线断言，不联网。

## 11. 测试文件归属（防并发写冲突）

| 代理 | 新建测试 | 允许修改的既有测试 |
| --- | --- | --- |
| A 隐私数据层 | `tests/test_privacy_persistence_fix.py` | `test_privacy_lifecycle.py`、`test_privacy_preferences.py`、`test_dossier_store.py`、`test_dossier_retention_schema.py` |
| B 助手核心 | `tests/test_assistant_identity_cost_fix.py` | `test_tools_heat.py`、`test_cost_accounting.py` |
| C 外发安全 | `tests/test_outbound_guard_fix.py` | `test_platform_sources.py`、`test_platform_api.py`、`test_platform_runner.py`、`test_platform_scheduler.py` |
| D Web/身份 | `tests/test_web_scope_action_fix.py` | `test_role_allowlists.py`、`test_profiles.py`、`test_monitor.py`、`test_batch.py`、`test_chat_action_channel.py`、`test_dossier_api.py` |
| E 配置 | `tests/test_model_gate_fix.py` | `test_models_api.py`、`test_model_registry.py`、`test_llm_resilience.py`、`test_llm_client_model_settings.py` |
| F 权威源 | `tests/test_authority_nvidia_fix.py` | `test_authority_pipeline.py` |
| G1 前端平台 UI | `tests/test_frontend_state_fix.py` | `test_website_chat.py`（仅若不冲突） |
| G2 前端 SSE/chat | `tests/test_frontend_sse_fix.py` | `test_website_chat.py`（仅若不冲突） |

> G1/G2 若都要改 `test_website_chat.py`：G2 改，G1 只新增自己的测试文件。

## 12. 文件所有权（写范围，越界前先问 Lead）

| 代理 | 独占文件 |
| --- | --- |
| A | `dossier/store.py`、`dossier/batches.py`、`dossier/service.py`、`assistant/tools_batch.py`、`assistant/tools_monitor.py`、`assistant/session_store.py`、`web/privacy_api.py` |
| B | `assistant/loop.py`、`assistant/tools_guard.py`、`assistant/tools_heat.py` |
| C | `platform/sources.py`、`platform/runner.py`、`platform/scheduler.py`、`retrieval/search.py`、`web/platform_api.py` |
| D | `web/app.py`（仅 scope 辅助 / chat 端点 / N1，不碰会话成本段）、`web/batch_api.py`、`web/monitor_api.py`、`dossier/subscriptions.py`、`dossier/profiles.py` |
| E | `llm/llm_client.py`、`llm/model_registry.py` |
| F | `assistant/skills/sources.json`、`assistant/skills/authority/**`、域目录 JSON |
| G1 | `web/static/platform.js`、`web/static/monitor.js`、`web/static/install.js`、`web/static/index.html` |
| G2 | `web/static/cards.js`、`web/static/batch.js`、`web/static/chat.js` |
| Lead | `core/privacy.py`、`web/app.py` 会话成本段、`README.md`、本文档、`web/static/profiles.js`（如需） |
