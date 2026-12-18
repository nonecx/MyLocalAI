# -*- coding: utf-8 -*-
"""报告 pipeline 契约 v2 回放测试（QA1）：scan31 形状 fixture + 截断降级/正常叙述两路。

覆盖契约 `.tmp/p0p1-contract.md` 第 5 节新增字段（并入 mainline 输出层失败归类）：
- LLM 截断（finish_reason=length）→ llm_status=error + errors.category=llm_bad_output，
  narrative.status=error 且 narrative.reason_code=llm_truncated，同 deadline 重试 1 次
  （共 2 次调用 + 2 条错误）；fallback 六段非空且标 code_fallback；
- facts 原文摘要（snippet 只取 entry.snippet，不回退 risk_reasons）、source_tier；
- metrics candidates=7 / hits=7 / e_scope=topic / growth_state=no_baseline；
- counts.deep 漏斗（executed=1, completed=0, degraded=1, with_claim=0,
  unreliable_no_claim=1）；comparison this/prev/delta 与 scope_changed；
- data_quality.degraded_events / by_stage；events=2 且 key_events=[]；
  publication_span / discovery_span / freshness。

全离线：不读生产库、不发起真实 LLM/网络调用。fixture 为 data/dossier.db
scan_id=31（query_id=13「美国中期大选」）7 条条目（E83–E89）的简化字段。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.platform.report import PatrolReport  # noqa: E402

QUERY_ID = 1
QUERY_NAME = "美国中期大选"
E_SCORE_31 = 37.63944574177961
AS_OF = "2026-12-18T12:00:00+08:00"
TRUNCATED_ERR = ("模型返回无法解析的JSON（finish_reason=length，"
                 "输出疑似被截断，content_len=1234）")

#: scan31 七条条目（E83–E89 简化字段；原文标题/摘要/URL/日期/档位取自只读 DB 抄录）。
SCAN31_ENTRIES = [
    {
        "id": 83, "title": "美国在政治极化与民生困境中迎来中期选举-新华网",
        "url": "http://www.xinhuanet.com/20261102/98f3c4e3336b4d13abed4a8cf7c390bc/c.html",
        "domain": "xinhuanet.com", "domain_tier": "权威媒体/辟谣平台",
        "snippet": "截至10月30日,中期选举的政治广告投入及预订金额已突破116亿美元,创美国选举周期广告支出新高...",
        "discovered_at": "2026-11-02", "e_score": E_SCORE_31,
        "risk_level": "notice", "status": "screened", "verdict_label": "",
        "deep_status": "not_triggered",
    },
    {
        "id": 84, "title": "美国中期选举将于11月3日举行 _光明网",
        "url": "https://world.gmw.cn/2026-10/23/content_39062094.htm",
        "domain": "world.gmw.cn", "domain_tier": "权威媒体/辟谣平台",
        "snippet": "2026年10月23日 -",
        "discovered_at": "2026-10-23", "e_score": E_SCORE_31,
        "risk_level": "notice", "status": "screened", "verdict_label": "",
        "deep_status": "not_triggered",
    },
    {
        "id": 85, "title": "北美观察丨美国中期选举倒计时 选情生变官司不断_新闻频道_央视网(cctv.com)",
        "url": "https://news.cctv.com/2026/10/31/ARTIKdhCs46MXDh2NM8ANRmy261031.shtml",
        "domain": "news.cctv.com", "domain_tier": "权威媒体/辟谣平台",
        "snippet": "当地时间10月30日,距离美国中期选举投票仅剩四天之际,美国知名选举分析机构库克政治报告当天...",
        "discovered_at": "2026-10-31", "e_score": E_SCORE_31,
        "risk_level": "notice", "status": "screened", "verdict_label": "",
        "deep_status": "not_triggered",
    },
    {
        "id": 86, "title": "江宇舟|两个美国,多个驴象:中期选举后的角力与共识",
        "url": "http://baijiahao.baidu.com/s?id=1883240606990336785&wfr=spider&for=pc",
        "domain": "baijiahao.baidu.com", "domain_tier": "自媒体/UGC",
        "snippet": "在无法解决基层民生困局的情况下，“两个美国、多个驴象”的矛盾将更为突出，未来两年的美国政坛将陷入一种攻讦、甩锅与勾结并存的态势。",
        "discovered_at": "2026-11-30", "e_score": E_SCORE_31,
        "risk_level": "notice", "status": "screened", "verdict_label": "",
        "deep_status": "not_triggered",
    },
    {
        "id": 87, "title": "美国中期大选的最新相关消息",
        "url": "https://3g.cnfol.com/news/guojicaijing/20261217/32448593.shtml",
        "domain": "3g.cnfol.com", "domain_tier": "未知来源",
        "snippet": "",
        "discovered_at": "2026-12-17", "e_score": E_SCORE_31,
        "risk_level": "notice", "status": "screened", "verdict_label": "",
        "deep_status": "not_triggered",
    },
    {
        "id": 88, "title": "美国中期选举",
        "url": "https://www.cls.cn/subject/12983",
        "domain": "cls.cn", "domain_tier": "未知来源",
        "snippet": "2026年11月10日 -",
        "discovered_at": "2026-11-10", "e_score": E_SCORE_31,
        "risk_level": "notice", "status": "screened", "verdict_label": "",
        "deep_status": "not_triggered",
    },
    {
        "id": 89, "title": "“对特朗普的公投”:中期选举后美国政治版图的历史性重组",
        "url": "http://www.beijingreview.com.cn/shishi/202611/t20261104_800450380.html",
        "domain": "beijingreview.com.cn", "domain_tier": "未知来源",
        "snippet": "美国2026年中期选举计票结果显示,民主党赢得胜利,完全控制了美国参、众两院。美国总统特朗普对《纽约时报》表示,“绝对愿意接受选举结果”,但同时强调了手中的“终极权力”否决权。",
        "discovered_at": "2026-11-04", "e_score": E_SCORE_31,
        "risk_level": "notice", "status": "verified", "verdict_label": "无可核实陈述",
        "deep_status": "degraded",
    },
]


def _entries():
    """给 scan31 fixture 补上 runner 会附带的字段（risk_reasons 与原文摘要故意不同）。"""
    out = []
    for raw in SCAN31_ENTRIES:
        entry = dict(raw)
        entry["query_id"] = QUERY_ID
        entry["topic_domain"] = "politics"
        entry["risk_reasons"] = ["热度 E 37.64/100", "无历史基准（不计增速）"]
        entry["spread_risk_score"] = 20.0
        entry["spread_risk_factors"] = {"heat": 37.64}
        entry["risk_score"] = None
        out.append(entry)
    return out


def _queries():
    return [{
        "id": QUERY_ID, "query": QUERY_NAME,
        "e": E_SCORE_31, "quality": "estimated", "domain": "politics",
        "domain_source": "inferred_text",
        "candidates": 7, "hits": 7, "existing_url_hits": 0,
        "growth": None, "growth_state": "no_baseline",
        "baseline_e": None, "baseline_scan_id": None,
        "e_basis": {"x": None, "y": None, "z": None,
                    "quality": "estimated", "estimated": True},
    }]


def _counters():
    """scan31：命中 7=新增 7+跨轮已见 0；深查执行 1（降级 1）；降级事件 2。"""
    return {
        "queries": 1, "candidates": 7, "new_candidates": 7, "candidate_hits": 7,
        "existing_url_hits": 0, "deduped": 0, "verified": 1, "degraded": 2,
        "batch_url_deduped": 0, "fingerprint_deduped": 0,
        "event_clusters": 2, "event_merged_entries": 3,
    }


def _prev_scan():
    """上轮覆盖 2 个话题（本轮 1 个）→ scope_changed；候选 4/深查 1/降级 6。"""
    return {"id": 30, "status": "completed", "queries": 2, "candidates": 4,
            "verified": 1, "degraded": 6}


def _failures():
    return [
        {"stage": "provider", "code": "rate_limited"},
        {"stage": "verification", "code": "analysis_degraded"},
    ]


class _LLMStub:
    """记录 (system, user) 调用；始终返回同一 (obj, err)。"""

    def __init__(self, obj=None, err=""):
        self.obj = obj
        self.err = err
        self.calls = []

    def __call__(self, system, user):
        self.calls.append((system, user))
        return self.obj, self.err


def _build(llm, **overrides):
    report = PatrolReport(llm_fn=llm, clock=lambda: AS_OF)
    kwargs = dict(scan_id=31, scan_status="completed", entries=_entries(),
                  queries=_queries(), counters=_counters(),
                  prev_scan=_prev_scan(), failures=_failures())
    kwargs.update(overrides)
    return report.build(**kwargs)


#: 正常 JSON 叙述（键名锁定契约；不含真假判定/过度断言/URL，entry_ids 均在 83–89）。
GOOD_LLM = {
    "title": "第 31 轮巡检报告：美国中期大选",
    "summary": "本轮覆盖 1 个监控话题，候选命中 7 条；深查执行 1 条，降级 1 条。",
    "topic_notes": [{"query": QUERY_NAME, "note": "候选 7 条，深查执行 1 条，有效核查 0 条。"}],
    "analysis": [{"point": "同一话题下多条报道可按事件阶段分别观察", "entry_ids": [83, 84]}],
    "risks": "风险档位均为关注，暂无高危或紧急条目。",
    "followups": ["继续观察美国中期大选热度变化"],
    "topic_reports": [{
        "query": QUERY_NAME,
        "conclusion": "本轮新增 7 条候选，话题热度暂无历史基准。",
        "key_findings": [{"text": "多条报道集中于中期选举议题", "entry_ids": [83, 84]}],
        "opinions": [{"text": "当前样本仅作传播风险观察", "entry_ids": [83]}],
        "trends": [{"text": "话题热度暂无历史基准", "entry_ids": []}],
        "comparisons": [{"text": "基准轮与本轮话题范围不同，仅作趋势参考", "entry_ids": []}],
        "causes": [], "impacts": [],
        "problems": [{"text": "有效核查 0 条，覆盖存在缺口", "entry_ids": []}],
        "opportunities": [],
        "entry_ids": [83, 84, 85, 86, 87, 88, 89],
    }],
}


class _Scan31Asserts:
    """两路（截断 fallback / 正常 JSON）都成立的代码汇总契约。"""

    payload: dict = {}
    stub: _LLMStub

    def test_counts_candidate_funnel_and_deep(self):
        counts = self.payload["counts"]
        self.assertEqual(counts["queries"], 1)
        self.assertEqual(counts["candidates"], 7)
        self.assertEqual(counts["candidate_hits"], 7)
        self.assertEqual(counts["new_candidates"], 7)
        self.assertEqual(counts["existing_url_hits"], 0)
        self.assertEqual(counts["batch_url_deduped"], 0)
        self.assertEqual(counts["fingerprint_deduped"], 0)
        self.assertEqual(counts["verified"], 1)      # = deep.executed
        self.assertEqual(counts["degraded"], 2)
        self.assertEqual(counts["risk"],
                         {"notice": 7, "suspect": 0, "high": 0, "urgent": 0})
        self.assertEqual(counts["verdicts"], {"无可核实陈述": 1})
        # 深查漏斗：E89 status=verified + deep_status=degraded + "无可核实陈述"
        self.assertEqual(counts["deep"], {
            "triggered": 1, "attempted": 1, "executed": 1, "completed": 0,
            "degraded": 1, "timeout_with_label": 0, "failed": 0, "not_triggered": 6,
            "no_claim": 1, "valid_no_claim": 0, "unreliable_no_claim": 1,
            "with_claim": 0, "risk_hits": 0})
        self.assertEqual(counts["event_clusters"], 2)
        self.assertEqual(counts["event_merged_entries"], 3)
        self.assertEqual(counts["degraded_by_stage"], {
            "provider": 1, "deep_degraded": 1, "deep_failed": 0,
            "dossier": 0, "query": 0, "scan": 0})

    def test_topic_stats_and_metrics(self):
        stat = self.payload["topic_stats"][0]
        self.assertEqual(stat["query"], QUERY_NAME)
        self.assertEqual(stat["candidates"], 7)     # len(group)
        self.assertEqual(stat["hits"], 7)
        self.assertEqual(stat["existing_url_hits"], 0)
        self.assertIsNone(stat["growth"])
        self.assertEqual(stat["growth_state"], "no_baseline")
        self.assertIsNone(stat["baseline_e"])
        self.assertIsNone(stat["baseline_scan_id"])
        self.assertEqual(stat["e_basis"], {"x": None, "y": None, "z": None,
                                           "quality": "estimated", "estimated": True})
        self.assertEqual(stat["deep"], self.payload["counts"]["deep"])
        self.assertEqual(stat["max_risk_level"], "notice")

        metrics = self.payload["sections"]["core_information"]["topics"][0]["metrics"]
        self.assertEqual(metrics["e"], 37.64)
        self.assertEqual(metrics["e_scope"], "topic")
        self.assertIsNone(metrics["growth_percent"])
        self.assertEqual(metrics["growth_state"], "no_baseline")
        self.assertIsNone(metrics["baseline_e"])
        self.assertEqual(metrics["candidates"], 7)
        self.assertEqual(metrics["hits"], 7)
        self.assertEqual(metrics["existing_url_hits"], 0)
        self.assertEqual(metrics["verified"], 1)
        self.assertEqual(metrics["with_claim"], 0)
        self.assertEqual(metrics["deep"], self.payload["counts"]["deep"])
        self.assertEqual(metrics["max_risk_level"], "notice")
        self.assertEqual(metrics["risk_scope"], "topic")
        self.assertEqual(metrics["risk_distribution"],
                         {"notice": 7, "suspect": 0, "high": 0, "urgent": 0})

    def test_facts_snippet_is_original_text_not_risk_reasons(self):
        facts = self.payload["sections"]["core_information"]["topics"][0]["facts"]
        self.assertEqual([f["entry_id"] for f in facts], [83, 84, 85, 86, 87, 88, 89])
        raw_by_id = {e["id"]: e for e in _entries()}
        for fact in facts:
            raw = raw_by_id[fact["entry_id"]]
            expected = raw["snippet"].strip() or "未提供"
            self.assertEqual(fact["snippet"], expected)
            if raw["snippet"]:
                self.assertEqual(fact["snippet"], raw["snippet"].strip())
            # snippet 是原文，绝不来自 risk_reasons；risk_reasons 另行保留
            self.assertEqual(fact["risk_reasons"], raw["risk_reasons"])
            self.assertNotIn(fact["snippet"], fact["risk_reasons"])
            self.assertNotEqual(fact["snippet"], "；".join(raw["risk_reasons"]))
            # source_tier / tier_rank 来自条目 domain_tier
            self.assertEqual(fact["source_tier"], raw["domain_tier"])
            self.assertEqual(fact["tier_rank"], {
                "官方权威": 0, "权威媒体/辟谣平台": 1, "一般门户媒体": 2,
                "自媒体/UGC": 3}.get(raw["domain_tier"], 4))
            self.assertEqual(fact["spread_risk_score"], 20.0)
            self.assertEqual(fact["spread_risk_factors"], {"heat": 37.64})
        # E83 原文摘要应为正文，不是 risk_reasons 文本
        e83 = facts[0]
        self.assertTrue(e83["snippet"].startswith("截至10月30日"))
        self.assertEqual(e83["source_tier"], "权威媒体/辟谣平台")
        self.assertEqual(e83["tier_rank"], 1)
        # E89：深查执行但降级、结论"无可核实陈述"→ 不计有效核查
        e89 = facts[-1]
        self.assertEqual(e89["deep_status"], "degraded")
        self.assertEqual(e89["verdict_label"], "无可核实陈述")
        self.assertEqual(e89["source_tier"], "未知来源")

    def test_events_two_and_key_events_empty(self):
        events = self.payload["events"]
        self.assertEqual(len(events), 2)
        self.assertEqual([e["event_id"] for e in events], ["EV1", "EV2"])
        self.assertEqual(events[0]["entry_ids"], [84, 85, 83])
        self.assertEqual(events[0]["event_stage"], "pre")
        self.assertEqual(events[1]["entry_ids"], [89, 86])
        self.assertEqual(events[1]["event_stage"], "post")
        self.assertEqual(self.payload["sections"]["core_information"]["events"], events)
        topic = self.payload["sections"]["core_information"]["topics"][0]
        self.assertEqual(topic["events"], events)
        # 过渡期：key_events 置空，不再复制 facts；事件由 events 承载
        self.assertEqual(topic["key_events"], [])
        # 资料/聚合页（E87、E88）不进事件，page_kind 附在 facts 上
        member_ids = {i for event in events for i in event["entry_ids"]}
        self.assertEqual(member_ids, {83, 84, 85, 86, 89})
        self.assertEqual(topic["facts"][4]["page_kind"], "aggregator")   # E87
        self.assertEqual(topic["facts"][5]["page_kind"], "topic_hub")    # E88
        for fact in topic["facts"]:
            if fact["entry_id"] not in (87, 88):
                self.assertNotIn("page_kind", fact)

    def test_publication_and_discovery_span(self):
        scope = self.payload["sections"]["scope_methodology"]
        self.assertEqual(scope["time_range"],
                         {"start": "2026-10-23", "end": "2026-12-17"})
        self.assertEqual(scope["publication_span"], {
            "start": "2026-10-23", "end": "2026-12-17", "basis": "published_at",
            "available": True, "covered": 7, "total": 7})
        self.assertEqual(scope["discovery_span"], {
            "start": "2026-10-23", "end": "2026-12-17", "basis": "first_seen_at",
            "available": True, "new_this_scan": 7})
        self.assertEqual(scope["freshness"], {
            "as_of": "2026-12-18", "within_7d": 1, "within_30d": 2,
            "older_30d": 5, "unknown": 0})
        self.assertEqual(len(scope["sources"]), 7)
        self.assertEqual(scope["source_tier_counts"], {
            "权威媒体/辟谣平台": 3, "自媒体/UGC": 1, "未知来源": 3})
        self.assertEqual(scope["sample_scope"]["candidate_hits"], 7)
        self.assertEqual(scope["sample_scope"]["new_candidates"], 7)
        self.assertEqual(scope["sample_scope"]["existing_url_hits"], 0)

    def test_comparison_and_data_quality(self):
        comparison = self.payload["comparison"]
        self.assertEqual(comparison["schema"], 2)
        self.assertTrue(comparison["available"])
        self.assertEqual(comparison["reason"], "scope_changed")
        self.assertEqual(comparison["comparable"], "scope_changed")
        self.assertTrue(comparison["scope_changed"])
        self.assertEqual(comparison["prev_scan_id"], 30)
        self.assertEqual(comparison["this_scan_id"], 31)
        self.assertEqual(comparison["prev_queries"], 2)
        self.assertEqual(comparison["this_queries"], 1)
        self.assertEqual(comparison["prev_status"], "completed")
        self.assertEqual(comparison["this_status"], "completed")
        metrics = comparison["metrics"]
        self.assertEqual(metrics["candidates"], {
            "label": "候选新增", "this": 7, "prev": 4, "delta": 3,
            "direction": "up", "better": "neutral",
            "text": "候选新增 7（上轮 4，+3；较上轮增加 3 条）"})
        self.assertEqual(metrics["verified"], {
            "label": "深查执行", "this": 1, "prev": 1, "delta": 0,
            "direction": "flat", "better": "neutral",
            "text": "深查执行 1（上轮 1，持平）"})
        self.assertEqual(metrics["degraded"], {
            "label": "降级事件", "this": 2, "prev": 6, "delta": -4,
            "direction": "down", "better": "good",
            "text": "降级事件 2（上轮 6，较上轮减少 4 次，改善）"})
        self.assertTrue(any("基准轮覆盖 2 个话题，本轮 1 个话题" in note
                            for note in comparison["notes"]))
        # 旧 changes 四键保持 delta 口径不变
        self.assertEqual(self.payload["changes"], {
            "prev_scan_id": 30, "candidates_delta": 3,
            "verified_delta": 0, "degraded_delta": -4})
        self.assertEqual(self.payload["sections"]["core_information"]["comparison"],
                         comparison)

        dq = self.payload["data_quality"]
        self.assertEqual(dq["status"], "degraded")
        self.assertEqual(dq["degraded_events"], 2)
        self.assertEqual(dq["by_stage"], {
            "provider": 1, "deep_degraded": 1, "deep_failed": 0,
            "dossier": 0, "query": 0, "scan": 0})
        self.assertEqual(dq["affected_entries"], [89])
        self.assertEqual(dq["warnings_count"], 0)
        self.assertEqual(dq["coverage"], {
            "candidates": 7, "deep_triggered": 1, "deep_executed": 1,
            "deep_completed": 0, "deep_degraded": 1, "deep_failed": 0,
            "not_triggered": 6})
        self.assertEqual(
            self.payload["sections"]["risks_limitations"]["data_quality"], dq)

    def test_notices_structured(self):
        notices = self.payload["notices"]
        by_code = {n["code"]: n for n in notices}
        self.assertEqual(by_code["source_degraded"]["count"], 1)
        self.assertEqual(by_code["source_degraded"]["severity"], "warning")
        self.assertEqual(by_code["source_degraded"]["stage"], "provider")
        self.assertEqual(by_code["deep_degraded"]["count"], 1)
        self.assertEqual(by_code["deep_degraded"]["entry_ids"], [89])
        self.assertEqual(by_code["deep_coverage_gap"]["count"], 6)
        self.assertEqual(by_code["deep_coverage_gap"]["severity"], "info")
        self.assertEqual(self.payload["sections"]["risks_limitations"]["notices"], notices)


class TestScan31TruncatedFallback(_Scan31Asserts, unittest.TestCase):
    """LLM 返回 finish_reason=length 截断错误：error/llm_bad_output + 重试 1 次 + 代码兜底。"""

    @classmethod
    def setUpClass(cls):
        cls.stub = _LLMStub(obj=None, err=TRUNCATED_ERR)
        cls.payload = _build(cls.stub)

    def test_llm_status_and_narrative_classification(self):
        payload = self.payload
        self.assertEqual(payload["report_schema"], 2)
        # 模型有响应但正文被截断：输出层失败记 error（不是“模型不可用”）
        self.assertEqual(payload["llm_status"], "error")
        self.assertEqual(payload["narrative"], {
            "status": "error",
            "reason_code": "llm_truncated",
            "reason_text": "模型输出被截断（finish_reason=length）",
            "impact": "仅影响 LLM 叙述字段；计数、条目与来源事实仍为代码汇总",
            "attempts": 2,
        })
        # 同 deadline 内重试 1 次：共 2 次调用；第二次 user 追加纠正提示
        self.assertEqual(len(self.stub.calls), 2)
        self.assertIn("上次输出无法解析/被截断", self.stub.calls[1][1])
        self.assertNotIn("上次输出无法解析/被截断", self.stub.calls[0][1])
        self.assertEqual(self.stub.calls[0][1].split("\n\n")[0],
                         self.stub.calls[1][1].split("\n\n")[0])
        # 两次失败的输出层错误都归 llm_bad_output（reason_code 才细分 llm_truncated）
        trunc_errors = [e for e in payload["errors"] if e["category"] == "llm_bad_output"]
        self.assertEqual(len(trunc_errors), 2)
        self.assertTrue(all(e["stage"] == "report" for e in trunc_errors))
        # detail 形如 “模型输出无法解析：<err>”（无“第 N 次尝试”后缀）；两次同 err
        self.assertEqual([e["detail"] for e in trunc_errors],
                         ["模型输出无法解析：" + TRUNCATED_ERR] * 2)
        self.assertFalse(any(e["category"] in ("llm_unavailable", "llm_truncated")
                             for e in payload["errors"]))
        # gaps 保留聚合类降级次数；叙述未生成只追加一条统一原因
        self.assertIn("本轮有 2 次降级", payload["gaps"])
        self.assertEqual(
            payload["gaps"].count("本轮未生成叙述性报告：模型输出无法解析"), 1)
        self.assertFalse(any("模型不可用" in g for g in payload["gaps"]))

    def test_fallback_title_and_summary(self):
        payload = self.payload
        self.assertEqual(payload["narrative_source"], "code_fallback")
        self.assertEqual(payload["title"], "第 31 轮巡检报告")
        self.assertEqual(payload["summary"], payload["sections"]["executive_summary"]
                         ["fallback_summary"])
        self.assertIn("候选命中 7 条（新增 7 条候选信息、跨轮 URL 已见 0 条）",
                      payload["summary"])
        self.assertIn("深查执行 1 条（完成 0 条、降级 1 条）", payload["summary"])
        self.assertIn("有效核查 0 条", payload["summary"])
        self.assertEqual(payload["sections"]["executive_summary"]["narrative_source"],
                         "code_fallback")
        self.assertEqual(payload["sections"]["risks_limitations"]["narrative"],
                         payload["narrative"])
        # 叙述未生成是 info（不是 warning），并带原因
        notice = next(n for n in payload["notices"]
                      if n["code"] == "narrative_unavailable")
        self.assertEqual(notice["severity"], "info")
        self.assertEqual(notice["count"], 1)
        self.assertEqual(notice["stage"], "report")
        self.assertIn("叙述总结未生成（模型输出被截断", notice["message"])
        self.assertIn("计数与来源事实为代码汇总，仍有效", notice["message"])

    def test_fallback_core_conclusions_and_key_findings(self):
        executive = self.payload["sections"]["executive_summary"]
        conclusions = executive["core_conclusions"]
        self.assertEqual(len(conclusions), 1)
        conclusion = conclusions[0]
        self.assertEqual(conclusion["query"], QUERY_NAME)
        self.assertEqual(conclusion["source"], "code_fallback")
        self.assertEqual(conclusion["entry_ids"], [83, 84, 85, 86, 87, 88, 89])
        self.assertIn("本轮新增 7 条，命中 7 条", conclusion["text"])
        self.assertIn("话题热度代理 E=37.64", conclusion["text"])
        self.assertIn("环比状态 暂无基准", conclusion["text"])
        self.assertIn("最高传播风险 关注", conclusion["text"])
        self.assertIn("深查执行/完成/降级 1/0/1，有效核查 0", conclusion["text"])

        findings = executive["key_findings"]
        self.assertEqual(len(findings), 3)           # 最多 3 条
        for item in findings:
            self.assertEqual(item["query"], QUERY_NAME)
            self.assertEqual(item["source"], "code_fallback")
            self.assertTrue(item["text"].startswith("《"))
            self.assertEqual(len(item["entry_ids"]), 1)
        # 风险档相同、E 相同 → 稳定序取前三条 E83/E84/E85；文本带来源域名与 tier
        self.assertEqual([f["entry_ids"] for f in findings], [[83], [84], [85]])
        self.assertIn("xinhuanet.com", findings[0]["text"])
        self.assertIn("权威媒体/辟谣平台", findings[0]["text"])

    def test_fallback_opinions(self):
        topic = self.payload["sections"]["core_information"]["topics"][0]
        self.assertEqual(len(topic["opinions"]), 1)
        opinion = topic["opinions"][0]
        self.assertEqual(opinion["source"], "code_fallback")
        self.assertEqual(opinion["entry_ids"], [])
        self.assertIn("本轮 7 条候选均为同一话题的不同报道/来源", opinion["text"])
        self.assertIn("风险档全部为 关注", opinion["text"])
        self.assertIn("6/7 未深查", opinion["text"])
        self.assertIn("不能据此判断内容可信度", opinion["text"])

    def test_fallback_insights_six_dimensions(self):
        insights = self.payload["sections"]["insights"]["topics"][0]
        self.assertEqual(insights["query"], QUERY_NAME)
        for dim in ("trends", "comparisons", "problems"):
            self.assertEqual(len(insights[dim]), 1, dim)
            item = insights[dim][0]
            self.assertEqual(item["source"], "code_fallback")
            self.assertEqual(item["entry_ids"], [])
            self.assertTrue(item["text"])
        for dim in ("causes", "impacts", "opportunities"):
            self.assertEqual(insights[dim], [], dim)
        trend = insights["trends"][0]["text"]
        self.assertIn("E=37.64", trend)
        self.assertIn("暂无历史基准", trend)
        comparison_text = insights["comparisons"][0]["text"]
        self.assertIn("候选新增 7（上轮 4，+3", comparison_text)
        self.assertIn("基准轮覆盖 2 个话题，本轮 1 个", comparison_text)
        problem = insights["problems"][0]["text"]
        self.assertIn("覆盖率缺口：有效核查 0 条、未深查 6 条", problem)
        self.assertIn("深查降级 1 条不计入有效核查", problem)

    def test_fallback_followups_and_executive_recommendations(self):
        self.assertEqual(self.payload["followups"], [
            "对 6 条未深查候选补充核查",
            "复核 1 条深查降级结论的可用性",
            "关注下轮热度变化",
        ])
        self.assertEqual(self.payload["sections"]["executive_summary"]
                         ["main_recommendations"], self.payload["followups"])
        self.assertEqual(self.payload["sections"]["risks_limitations"]["followups"],
                         self.payload["followups"])
        self.assertEqual(self.payload["topic_notes"], [])
        self.assertEqual(self.payload["analysis"], [])
        self.assertEqual(self.payload["risks"], "")


class TestScan31NormalJSON(_Scan31Asserts, unittest.TestCase):
    """LLM 返回正常 JSON：叙述字段用 llm 原文并标 source="llm"，代码事实不变。"""

    @classmethod
    def setUpClass(cls):
        cls.stub = _LLMStub(obj=GOOD_LLM, err="")
        cls.payload = _build(cls.stub)

    def test_llm_status_ok_and_no_retry(self):
        payload = self.payload
        self.assertEqual(payload["llm_status"], "ok")
        self.assertEqual(payload["narrative_source"], "llm")
        self.assertEqual(payload["narrative"]["status"], "ok")
        self.assertEqual(payload["narrative"]["reason_code"], "ok")
        self.assertEqual(payload["narrative"]["attempts"], 1)
        self.assertEqual(len(self.stub.calls), 1)
        self.assertNotIn("上次输出无法解析/被截断", self.stub.calls[0][1])
        self.assertEqual(payload["sections"]["executive_summary"]["narrative_source"],
                         "llm")
        self.assertEqual(payload["title"], GOOD_LLM["title"])
        self.assertEqual(payload["summary"], GOOD_LLM["summary"])
        self.assertEqual(payload["followups"], GOOD_LLM["followups"])
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["gaps"], ["本轮有 2 次降级"])
        # 叙述成功生成 → 不产生 narrative_unavailable 提示（只有真实降级/缺口提示）
        codes = [n["code"] for n in payload["notices"]]
        self.assertNotIn("narrative_unavailable", codes)
        self.assertEqual(codes, ["source_degraded", "deep_degraded",
                                 "deep_coverage_gap"])

    def test_llm_items_marked_source_llm(self):
        payload = self.payload
        self.assertEqual(payload["topic_notes"], [{
            "query": QUERY_NAME,
            "note": "候选 7 条，深查执行 1 条，有效核查 0 条。",
            "source": "llm"}])
        self.assertEqual(payload["analysis"], [{
            "point": "同一话题下多条报道可按事件阶段分别观察",
            "entry_ids": [83, 84], "source": "llm"}])
        self.assertEqual(payload["risks"], GOOD_LLM["risks"])

        executive = payload["sections"]["executive_summary"]
        self.assertEqual(executive["core_conclusions"], [{
            "query": QUERY_NAME,
            "text": "本轮新增 7 条候选，话题热度暂无历史基准。",
            "entry_ids": [83, 84, 85, 86, 87, 88, 89],
            "source": "llm"}])
        self.assertEqual(executive["key_findings"], [{
            "query": QUERY_NAME, "text": "多条报道集中于中期选举议题",
            "entry_ids": [83, 84], "source": "llm"}])
        self.assertEqual(executive["main_recommendations"],
                         ["继续观察美国中期大选热度变化"])

        topic = payload["sections"]["core_information"]["topics"][0]
        self.assertEqual(topic["opinions"], [{
            "text": "当前样本仅作传播风险观察", "entry_ids": [83], "source": "llm"}])

        insights = payload["sections"]["insights"]["topics"][0]
        self.assertEqual(insights["trends"], [{
            "text": "话题热度暂无历史基准", "entry_ids": [], "source": "llm"}])
        self.assertEqual(insights["comparisons"], [{
            "text": "基准轮与本轮话题范围不同，仅作趋势参考",
            "entry_ids": [], "source": "llm"}])
        self.assertEqual(insights["problems"], [{
            "text": "有效核查 0 条，覆盖存在缺口", "entry_ids": [], "source": "llm"}])
        for dim in ("causes", "impacts", "opportunities"):
            self.assertEqual(insights[dim], [], dim)

    def test_normal_json_does_not_change_code_facts(self):
        # 叙述来源变了，但计数/时间跨度/事件等代码事实与截断路一致
        self.assertEqual(self.payload["counts"]["deep"]["unreliable_no_claim"], 1)
        self.assertEqual(self.payload["topic_stats"][0]["growth_state"], "no_baseline")
        self.assertEqual([e["event_id"] for e in self.payload["events"]],
                         ["EV1", "EV2"])
        self.assertEqual(self.payload["sections"]["scope_methodology"]
                         ["publication_span"]["end"], "2026-12-17")
        self.assertEqual(self.payload["data_quality"]["degraded_events"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
