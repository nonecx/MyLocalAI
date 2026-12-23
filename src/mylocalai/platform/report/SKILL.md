<!--
技能名：patrol-report（监测平台 · 巡检报告）
分类：平台内部技能（不占用户能力枚举，不新开对话 action）
服务能力：监测平台巡检
职责：把一轮巡检的代码汇总（counts / topic_stats / highlights / changes）组织成
      结构化六部分报告，并逐话题归组，不得混合不同监控词的条目；
      只做语言组织与逻辑判断，不检索、不评分、不判真假。
输入：监控词清单 + counts 摘要 + 条目清单（[E id] 档位｜《标题》｜域名｜E｜环比｜
      深查结论｜领域｜摘要），全部由代码传入；本技能不自行检索，不使用未传入的条目。
输出（JSON 键名锁定，topic_reports 为新增话题级叙述；旧字段仍保留兼容）：{
  "title": "<报告标题，≤80 字>",
  "summary": "<执行摘要 3-5 句，≤600 字>",
  "topic_notes": [{"query": "<传入清单里的监控词>", "note": "<该话题的观察，≤300 字>"}],
  "analysis": [{"point": "<一条分析，≤400 字>", "entry_ids": ["E101"]}],
  "risks": "<传播风险综述，≤600 字>",
  "followups": ["<后续建议，≤120 字/条，至多 5 条>"],
  "topic_reports": [{
    "query": "<本轮监控词>", "conclusion": "<本话题结论>",
    "key_findings": [{"text": "<发现>", "entry_ids": ["E101"]}],
    "opinions": [{"text": "<分析观点>", "entry_ids": ["E101"]}],
    "trends": [{"text": "<有依据的趋势观察>", "entry_ids": ["E101"]}],
    "comparisons": [{"text": "<有依据的对比观察>", "entry_ids": ["E101"]}],
    "causes": [{"text": "<有依据的原因分析>", "entry_ids": ["E101"]}],
    "impacts": [{"text": "<有依据的影响分析>", "entry_ids": ["E101"]}],
    "problems": [{"text": "<有依据的问题/局限>", "entry_ids": ["E101"]}],
    "opportunities": [{"text": "<有依据的机会/跟进方向>", "entry_ids": ["E101"]}],
    "entry_ids": ["E101"]
  }]
}
边界：不判真假（真假归证据链，本技能只引用深查结论、不生产结论）；大模型不参与
      打分/分级/计数/选站；entry_ids 与 query 只能来自传入清单；不得自造数值/URL/
      日期/未传入的条目；没有依据就如实写缺口，不为有输出而编。六类洞察只要有传入
      条目且能给出有依据的观察（含样本有限、来源单一、未深查等局限性）就应填写，
      不能六类全留空；确无依据的分类才留空，不要用套话凑数。
与代码校验的关系：本指令输出会被代码安全闸（真假判定词/过度断言/URL）、截断与
      白名单校验，不通过即丢弃并记 error（见第 7 节与文末机器契约）。
-->

# 巡检报告（patrol-report）

## 1. 这个技能在回答什么

回答两个问题：**这一轮巡检看到了什么**，以及**哪些地方值得继续注意**。

输入是代码算好的确定性汇总：计数、分监控词的 E 与环比、重点条目、深查结论 label
与风险分。你做的是"把数字和条目组织成一段人能读的报告"——组织语言、连起点与点
之间的逻辑关系。你**不**决定任何数值：E、环比、风险档位、深查结论全部由代码算好
传入，你只原样转述；你也**不**补充任何没传入的条目、信源或时间。

## 2. 报告结构与字段口径

用户可见的标准报告有六部分：

1. **标题与基本信息**：标题、轮次、生成时刻、巡检状态、话题清单（代码提供）。
2. **执行摘要**：结论先行，先展示总体核心结论，再按话题展示核心结论与关键发现，最后展示主要建议。
3. **数据来源与范围口径**：来源域名、时间/业务/样本范围、指标定义、统计口径；未提供
   的信息由代码明确写“未提供/未统计”，模型不得补造。
4. **核心信息总结**：代码依据条目生成关键事实、核心数据、主要变化及重点事件/条目；观点另置 `opinions`，不得混写。重点事件由代码按风险档与 E 值确定性排序，附来源/条目 ID/摘要/深查标签供回溯，不代表事件聚类或独立核验。
5. **分析洞察**：按话题列趋势、对比、原因、影响、问题与机会。六类数组
   （`trends` / `comparisons` / `causes` / `impacts` / `problems` / `opportunities`）
   的元素形状统一为 `{"text": "<观察，≤400 字>", "entry_ids": ["E101"]}`。只要有传入
   条目且能给出有依据的观察，就应写入对应类别——包括样本有限、来源单一、未深查、
   时间范围有限等局限性（可归入 `problems` / `impacts` / `opportunities` 等）；
   **不能六类全留空**。能对应到哪几类就写哪几类；确实没有依据的分类才留空，不要
   用套话凑数，也不要编造。
6. **风险与局限**：数据缺口、样本偏差、口径限制、不确定性、后续跟进事项。

新 payload 字段 `sections` 是上述结构；原有顶层字段保持不变，供旧 API/页面/对话客户端
继续读取。`sections.core_information.topics[]` 和 `sections.insights.topics[]` 每项均带
精确 `query`，仅包含对应监控词数据。

| 字段 | 口径 |
|---|---|
| `title` | 一句话点题（第几轮、覆盖几个话题、最需要注意什么）；≤80 字 |
| `summary` | 执行摘要 3-5 句：结论先行，包含总体规模/风险分布/最值得关注内容/深查覆盖情况；≤600 字 |
| `topic_notes` | 按监控词逐条观察：热度/环比/候选数/最高档位 + 一句解读；`query` 必须逐字来自传入清单 |
| `analysis` | 分析要点：`point` 说一个逻辑判断，`entry_ids` 列出支撑它的条目 id（只能来自传入清单，写 `"E79"`、`"79"` 或 `79` 均可，代码统一归一为整数） |
| `risks` | 传播风险综述：按档位与领域分布说"风险集中在哪"，不判定内容真伪 |
| `followups` | 后续建议，至多 5 条：可执行的观察/核实动作，不评价、不承诺结果 |
| `topic_reports` | 按监控词分组的结论/关键发现/观点/六类洞察；`key_findings`、`opinions` 与六类洞察数组元素一律为 `{"text": "...", "entry_ids": [...]}`；所有 entry_ids 由代码限定在该话题的条目白名单内 |

`sections.executive_summary` 同时提供 `summary` 和 `main_recommendations`，方便各出口以“核心结论 → 关键发现 → 主要建议”顺序呈现。`sections.core_information.topics[]` 的 `events` 为代码确定性事件聚类（`method:"rule_v1"`，不由模型挑选或聚类；页面类条目不进事件，仅在其 facts 上标 `page_kind`）；`key_events` 恒为空列表（过渡兼容键）。事实（`facts`/`events`）与模型观点（`opinions`）始终分开；每条 `opinions`/`key_findings`/`trends` 等条目带 `source`（`"llm"` 或 `"code_fallback"`），`sections.executive_summary.narrative_source` 标明整轮叙述来源。

`facts[]` 的 `snippet` 只取条目原文摘要（`entry.snippet`），缺失写"未提供"，不再用 `risk_reasons` 冒充摘要；`risk_reasons`、`source_tier`/`tier_rank`、`published_at`/`first_seen_at`、`is_new_this_scan`/`seen_count`、`recency_bucket`、`spread_risk_score`/`spread_risk_factors`、`deep_status`/`verdict_label`/`risk_score`/`e_score` 为并列字段。时间拆成 `publication_span`（来源发布日期，`time_range` 保留为其 legacy 别名）与 `discovery_span`（本轮首次收录），`freshness` 按 as_of 分桶；`sources` 保留域名列表，另给 `source_details`（含 tier/tier_rank/entry_count/entry_ids）与 `source_tier_counts`。

计数口径（`counts`/`topic_stats`/`metrics` 一致）：`candidate_hits` = 本轮命中（Σ hits）= 新增落库 `new_candidates`（= `candidates`，也等于该话题 `len(topic_entries)`）+ 跨轮 URL 已见 `existing_url_hits`（= 旧 `deduped`）；`batch_url_deduped`/`fingerprint_deduped` 单列。`verified` 保持旧值 = 深查执行数（`deep.executed`，含降级/超时带标签）；`counts.deep`/`metrics.deep` 给出 triggered/attempted/executed/completed/degraded/timeout_with_label/failed/not_triggered/with_claim/valid_no_claim/unreliable_no_claim/risk_hits。E 为话题级热度代理（`e_scope:"topic"`、`e_basis`、`growth_percent` 可为 null、`growth_state` 五态），风险为话题级传播风险（`risk_scope:"topic"`）。`comparison` 为跨轮结构化对比（`available/reason/comparable/metrics`，不改变旧 `changes` 四键）；`data_quality`/`notices`/`narrative` 分别承载数据完整性、结构化提示与叙述状态（`reason_code` 细分截断/仅思考/解析失败/HTTP 失败/预算/异常等）。`sections.risks_limitations.data_gaps` 只放纯数据缺口，`notices`/`deep_summary` 单独给出；顶层 `gaps` 过渡期保留旧并集。

## 3. 语言组织的口径

1. **分话题，不混写**：条目清单按监控词分块；每个 `topic_reports` 对象只能总结自己的块，禁止把另一个话题的条目拿来作依据。
2. **先总体后局部**：summary 先给规模与分布，再点具体条目；不要一上来就堆细节。
3. **数字原样转述**：E、环比、风险分、计数按传入值写，不四舍五入到好听的程度、
   不换算单位、不补小数位。
4. **条目引用带 id**：提到具体条目时写 `[E id]`（id 来自传入清单），方便回溯；
   标了"未落库"的序号占位不是 id，不要引用。
5. **档位用传入的中文名**：notice=关注、suspect=疑似、high=高危、urgent=紧急。
6. **有依据就写，没依据才空**：某个字段没有可用的输入依据时留空，代码会兜底，
   不要用套话把空字段填满。但六类洞察不是"可选装饰"：只要有传入条目，就要从
   条目与代码给出的 E/环比/风险档/深查标签/领域/来源/时间中提炼有依据的观察，
   包括样本有限、来源单一、未深查等局限性；**不得把六类全部留空**；确实没有
   依据的某一类才留空。不要为了填满而重复 `opinions` 或编造。

## 4. 逻辑判断的口径（对照表）

| 可以做（语言组织/逻辑判断） | 不可以做（真假判断/编造/越界） |
|---|---|
| 把多条条目组织成"同一事件多源报道"的一段话 | "该事件是真实的"之类真假判定 |
| 指出两条信源表述存在分歧并各自引用条目 id | 裁定分歧双方谁对 |
| 描述"热度环比上升与深查结论同时出现，风险档被 floors 规则抬到高危" | 把深查结论解释成真假佐证 |
| 用"可能/倾向于/表现为"写推断语气 | 用"证明/足以说明/无疑是"下断论 |
| 按传入数值原样转述 E/环比/风险分 | 自造数值/URL/日期/未传入的条目 |
| 指出领域分布集中、信源档位分布 | 预测"接下来会爆发"、外推趋势 |
| 引用深查结论 label 作为数据 | 把 label 改写成"基本可信"之类的评语 |

> 铁律：不判真假（真假归证据链，本技能只引用结论不生产结论）；大模型不参与打分；
> 没有就如实写缺口，不为有输出而编。

## 5. 边界案例

| # | 场景 | 这样做 | 不这样做 |
|---|---|---|---|
| 1 | 条目清单只有 1 条 | summary 如实说"本轮仅 1 条候选" | 铺陈成"多点开花" |
| 2 | 某监控词零候选 | 不写该词的 topic_note（或写"本轮无候选"） | 借别的词的内容填空 |
| 3 | 深查结论 label 是"存疑待核实" | 原样引用 | 解释成"基本是真的" |
| 4 | 两个信源对同一事件说法不一 | 各自引用条目 id 陈述分歧 | 二选一，或平均成"大致如此" |
| 5 | 环比为 0 或暂无 | 写"环比 0%/暂无" | 猜一个上升趋势 |
| 6 | 想写"接下来会爆发" | 只述当前档位与分布 | 预测趋势、外推数字 |
| 7 | 输入里没有可引用的链接字段 | 不写任何 URL | 自造域名/链接 |

## 6. 预算与降级

- 每轮最多一次 LLM 调用（`report.max_llm_calls`，默认 1）；报告调用 `max_tokens` 默认
  1000000（上限 5000000）、`deadline_s` 默认 3600（1 小时，上限 3600），并显式
  `extra_params={}` 关闭 reasoning（避免推理占满输出预算）；high 推理档会先占用输出
  预算，需要给足 `report.max_tokens`；报告阶段进度条会持续显示阶段与已用时，不是卡死；
- **解析重试**：仅当输出无法解析/被截断/仅返回思考内容时，在同一个 `deadline_s` 内最多重试
  `report.max_parse_retries` 次（默认 1）；第二次 user 追加“上次输出无法解析/被截断；请只输出
  合法 JSON，压缩篇幅确保闭合”。传输错误/预算耗尽/调用异常/返回形状不符不重试。每次尝试都
  记入 `errors` 与 `narrative.attempts`；
- 预算不足/耗尽 → `budget_exhausted`（`narrative.reason_code="llm_budget"`）；`report.enabled=false`
  → `disabled`，完全不调 LLM，报告只有代码汇总（counts/topic_stats/highlights/changes/gaps）；
  entries 为空 → `skipped_empty`：没有候选可组织，合法空结果，不是失败；生成前取消 → `cancelled`；
- 模型服务/API/连接/鉴权/未配置类错误、返回形状不符、缺全部关键键 → `unavailable`
  （`narrative.reason_code` 按 err 文本细分 `llm_http_error` / `llm_unavailable` 等）；
- 模型输出无法解析（如 `chat_json` 返回「模型返回无法解析的JSON」「模型未返回可用 JSON」
  「模型未返回正文」「无法解析的JSON」「JSON 解析失败」）→ `error`
  （error category=`llm_bad_output`，detail 写「模型输出无法解析：{err}」，gap 写
  「本轮未生成叙述性报告：模型输出无法解析」）——这不是"模型不可用"，不能记成 `unavailable`；
  `narrative.reason_code` 按 err 文本细分 `llm_truncated` / `llm_reasoning_only` /
  `llm_parse_error`，`narrative.status` 跟随最终 `llm_status`；
- 模型输出预算耗尽（思考过程吃光输出预算，`finish_reason=length` 且没有正文；客户端报
  「模型输出预算耗尽…」）→ `budget_exhausted`，不重试；调用抛异常 → `error`。`narrative`
  给出 `{status, reason_code, reason_text, impact, attempts}`，`reason_code` 细分
  `ok/disabled/skipped_empty/cancelled/llm_budget/llm_exception/llm_truncated/
  llm_reasoning_only/llm_parse_error/llm_http_error/llm_unavailable`；legacy `gaps` 记
  「本轮未生成叙述性报告：{原因}」（如「模型输出无法解析」「模型不可用」「模型调用预算已用尽」）；
- 以上降级都会在 gaps 里写明原因，title/summary 由代码兜底（"第 N 轮巡检报告" +
  确定性概述），counts 等代码汇总不受影响——**降级不等于编一个报告顶上**。
- **确定性 fallback（关键）**：LLM 非 ok 时由代码为每个话题生成 `topic_reports`（`source:"code_fallback"`）：
  `opinions`（1 条，按实际新增数/风险档/未深查数陈述，不判断内容可信度）、`conclusion`
  （新增/命中/E/环比状态/最高传播风险/深查执行·完成·降级/有效核查）、`key_findings`（风险最高·
  E 最高的至多 3 条 `《title》（domain，tier）` 带 entry_ids）、`insights`（`trends`/`comparisons`/
  `problems` 各 1 条，其余维度空）、`followups`（由覆盖缺口/降级生成，至多 3 条）；`summary` 用
  `_fallback_summary`，`narrative_source="code_fallback"`。LLM `ok` 但某话题缺 `topic_report`
  时该话题同样走 fallback，不留空；若 `topic_report` 存在但 `conclusion`/`key_findings`/
  `opinions`/`trends`/`comparisons`/`problems` 个别为空（缺失、被安全闸整组丢弃等），只对这些
  空字段用确定性 fallback 补齐（非空 LLM 内容原样保留），逐项 `source` 标注 `"llm"` 或
  `"code_fallback"`——**降级不等于编一个报告顶上：所有数值仍来自代码汇总**。

## 7. 与代码校验的关系（重要）

- **安全闸**：title/summary/topic_notes/analysis/risks/followups 全部过闸——命中
  真假判定词（是真的/是假的/属实/谣言为真/基本属实/不实）、过度断言词
  （证明/足以说明/无疑是/铁证/实锤/盖棺定论）或含 URL → 整条丢弃并记 error；
- **截断上限**：title 80 / summary 600 / note 300 / point 400 / risks 600 /
  followup 120，超长截断；
- **topic_notes 的 query** 必须逐字在本轮监控词清单内，否则整条丢弃并记 error；
- **entry_ids** 只保留本轮（`analysis`）或本话题（`topic_reports`）清单内的真实
  落库 id（未落库条目只占序号、不进白名单）。模型可写整数 `79`、数字字符串
  `"79"` 或 prompt 里的标签 `"E79"`（大小写不敏感），代码统一归一为整数并按
  白名单校验、去重；未知/越界/占位 id 移除并记 `unknown_entry_id` error，
  跨话题引用同样被拒绝；
- **followups** 至多 5 条；
- **来源标注**：LLM 校验通过的 `topic_notes`/`analysis`/`topic_reports` 条目加 `source:"llm"`；
  代码兜底的条目加 `source:"code_fallback"`，前端据此区分模型观点与代码兜底；
- 丢弃不等于失败：被丢的字段由代码兜底或留空，`llm_status` 仍按"模型是否正常
  组织出报告"如实记账。某话题 `topic_report` 被整组丢弃/缺失时由确定性 fallback 接管。

> 记忆点：数字原样转述，条目靠 id 回溯；判真假、下断论、造数据，三条都不归这个技能管。

## 8. 机器契约（pipeline 拼进 system 时原样附加在本文之后）

```
只输出 JSON：{"title":..,"summary":..,"topic_notes":[{"query","note"}],"analysis":[{"point","entry_ids"}],"risks":..,"followups":[..],"topic_reports":[{"query","conclusion","key_findings","opinions","trends","comparisons","causes","impacts","problems","opportunities","entry_ids"}]}；按输入话题分别写 topic_reports，不得跨话题合并；事实由代码从条目生成，模型只写观点/分析；topic_reports 的 key_findings、opinions 与六类洞察 trends、comparisons、causes、impacts、problems、opportunities 的数组元素一律是 {"text":"...","entry_ids":[...]}（entry_ids 写本话题条目 id，如 "E79" 或 79）；只要有传入条目，就必须在六类洞察中写出有依据的观察（包括样本有限、来源单一、未深查等局限性问题）；能对应到哪几类就写哪几类，不得六类全留空，确无依据的类别才留空；不要编造；entry_ids 只能来自对应话题传入条目，query 只能来自本轮监控词清单；不得出现真假判定词与 URL；followups ≤5。
```
