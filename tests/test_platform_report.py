# -*- coding: utf-8 -*-
"""巡检报告技能测试（report-core）：聚合、LLM 叙述、安全闸、截断、降级、坏输入。

全离线：stub llm_fn / 注入 rules / 临时 JSON 文件，不起网络、不碰真实 LLM
（默认 llm_fn 用 sys.modules 注入假 llm_client 验证 chat_json 适配参数）。
"""

from __future__ import annotations

import json
import sys
import types
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.platform import rules as pr  # noqa: E402
from mylocalai.platform.report import PatrolReport  # noqa: E402
from mylocalai.platform.report.pipeline import (  # noqa: E402
    REPORT_LLM_STATUSES, _has_url, _overclaim_unsafe, _truth_verdict_unsafe)

#: payload 顶层键（report_schema=2：旧键保留 + 新契约 additive 字段）
PAYLOAD_KEYS = {"scan_id", "as_of", "scan_status", "llm_status", "title", "summary",
                "counts", "topic_stats", "highlights", "changes", "topic_notes",
                "analysis", "risks", "followups", "gaps", "errors", "sections",
                # ---- schema 2 additive ----
                "report_schema", "narrative_source", "comparison", "data_quality",
                "notices", "narrative", "events"}

#: 一份合法的 LLM 返回（键名锁定契约）
GOOD_LLM = {
    "title": "第 7 轮巡检报告：技术领域热度攀升",
    "summary": "本轮覆盖 1 个监控话题，发现 6 条候选信息，完成深查 4 条；"
               "高危 2 条、紧急 1 条，风险集中在技术与财经领域。",
    "topic_notes": [{"query": "话题A", "note": "热度 55，环比上升 25%，候选 6 条。"}],
    "analysis": [{"point": "技术领域多条条目同期出现，可按同一事件的多源报道观察",
                  "entry_ids": [101, 102]}],
    "risks": "高危与紧急条目集中在技术领域，建议持续观察档位变化。",
    "followups": ["继续观察话题A的热度变化", "补充权威信源交叉验证"],
    "topic_reports": [{
        "query": "话题A", "conclusion": "话题A出现多条候选，需继续观察。",
        "key_findings": [{"text": "多条条目涉及同一监控话题", "entry_ids": [101, 102]}],
        "opinions": [{"text": "当前样本可用于继续观察", "entry_ids": [101]}],
        "trends": ["热度环比上升"], "comparisons": [], "causes": [],
        "impacts": [], "problems": [], "opportunities": [], "entry_ids": [101, 102],
    }],
}

#: runner 记账（六条候选、四条已深查、一条跨轮去重、零降级）
COUNTERS = {"queries": 1, "candidates": 6, "verified": 4, "deduped": 1, "degraded": 0}

#: _run 的"未传"哨兵：区分"用默认输入"与"显式传 None/坏值"
_UNSET = object()


def _entry(**kw):
    """一条信息流条目（runner 现状形状；字段可缺）。"""
    base = {"query_id": 1, "title": "某平台传言条目", "url": "https://a.example/x",
            "domain": "a.example", "domain_tier": "media",
            "snippet": "这是一段用于测试的原文摘要，包含具体信息。",
            "topic_domain": "technology", "topic_domain_source": "inferred_text",
            "discovered_at": "2026-11-24T10:00:00+08:00", "e_score": 50.0,
            "e_prev": 40.0, "risk_level": "suspect", "risk_reasons": ["热度 E 50/100"],
            "status": "verified", "verdict_label": "存疑待核实", "risk_score": 42.0,
            "dossier_id": None, "markers": 2}
    base.update(kw)
    return base


def _query(**kw):
    """一条监控词统计（runner 现状形状；growth 可能缺）。"""
    base = {"id": 1, "query": "话题A", "e": 55.0, "quality": "estimated",
            "candidates": 6, "domain": "technology", "domain_source": "inferred_text"}
    base.update(kw)
    return base


def _entries():
    """六条条目：notice×2（未深查）、suspect×1、high×2、urgent×1（同属 query_id=1）。

    深查记账以条目为准：4 条 status=verified（深查完成），2 条 status=screened
    （未进入深查）——与 COUNTERS 的"六条候选、四条已深查"口径一致。
    """
    return [
        _entry(id=101, title="条目一", risk_level="suspect", e_score=50.0,
               verdict_label="存疑待核实", risk_score=42.0, topic_domain="technology"),
        _entry(id=102, title="条目二", risk_level="high", e_score=60.0,
               verdict_label="高风险谣言", risk_score=80.0, topic_domain="finance"),
        _entry(id=103, title="条目三", risk_level="urgent", e_score=90.0,
               verdict_label="疑似谣言", risk_score=70.0, topic_domain="technology"),
        _entry(id=104, title="条目四", risk_level="notice", e_score=10.0,
               verdict_label="", risk_score=None, topic_domain="", status="screened"),
        _entry(id=105, title="条目五", risk_level="high", e_score=60.0,
               verdict_label="高风险谣言", risk_score=80.0, topic_domain="technology"),
        _entry(id=106, title="条目六", risk_level="notice", e_score=99.0,
               verdict_label="", risk_score=None, topic_domain="", status="screened"),
    ]


class StubLLM:
    """记录调用的 llm_fn stub：(obj, err) 或抛异常。"""

    def __init__(self, obj=None, err="", exc=None):
        self.obj = obj
        self.err = err
        self.exc = exc
        self.calls = []

    def __call__(self, system, user):
        self.calls.append((system, user))
        if self.exc is not None:
            raise self.exc
        return self.obj, self.err


def _run(entries=_UNSET, queries=_UNSET, counters=_UNSET, llm=None, **kw):
    """便捷 build：默认一套合法输入；返回 (payload, stub)。"""
    stub = llm or StubLLM(obj=GOOD_LLM, err="")
    report = PatrolReport(rules=kw.pop("rules", None), llm_fn=stub,
                          clock=kw.pop("clock", None))
    payload = report.build(
        scan_id=kw.pop("scan_id", 7),
        scan_status=kw.pop("scan_status", "completed"),
        entries=_entries() if entries is _UNSET else entries,
        queries=[_query()] if queries is _UNSET else queries,
        counters=COUNTERS if counters is _UNSET else counters,
        prev_scan=kw.pop("prev_scan", None),
        warnings=kw.pop("warnings", None),
        cancel_check=kw.pop("cancel_check", None),
    )
    return payload, stub


class TestAggregate(unittest.TestCase):
    """_aggregate：纯代码汇总（零 LLM）。"""

    def test_counts_distributions(self):
        payload, _ = _run()
        counts = payload["counts"]
        self.assertEqual(counts["queries"], 1)
        self.assertEqual(counts["candidates"], 6)
        # 新契约：counts.verified = 深查执行数（= counts.deep.executed，由条目推导），
        # 不再直接取 counters.verified；fixture 中 4 条 verified、2 条未深查。
        self.assertEqual(counts["verified"], 4)
        self.assertEqual(counts["deduped"], 1)
        self.assertEqual(counts["degraded"], 0)
        self.assertEqual(counts["risk"],
                         {"notice": 2, "suspect": 1, "high": 2, "urgent": 1})
        self.assertEqual(counts["verdicts"],
                         {"存疑待核实": 1, "高风险谣言": 2, "疑似谣言": 1})
        self.assertEqual(counts["domains"], {"technology": 3, "finance": 1})
        # ---- schema 2：候选漏斗 + deep 漏斗 + 事件 + 分阶段降级（additive）----
        self.assertEqual(counts["candidate_hits"], 6)
        self.assertEqual(counts["new_candidates"], 6)
        self.assertEqual(counts["existing_url_hits"], 1)   # 旧 keys 缺席时回退 deduped
        self.assertEqual(counts["batch_url_deduped"], 0)
        self.assertEqual(counts["fingerprint_deduped"], 0)
        self.assertEqual(counts["event_clusters"], 6)      # 6 条单条事件（标题互不相似）
        self.assertEqual(counts["event_merged_entries"], 0)
        self.assertEqual(counts["degraded_by_stage"], {
            "provider": 0, "deep_degraded": 0, "deep_failed": 0,
            "dossier": 0, "query": 0, "scan": 0})
        self.assertEqual(counts["deep"], {
            "triggered": 4, "attempted": 4, "executed": 4, "completed": 4,
            "degraded": 0, "timeout_with_label": 0, "failed": 0, "not_triggered": 2,
            "no_claim": 0, "valid_no_claim": 0, "unreliable_no_claim": 0,
            "with_claim": 4, "risk_hits": 4})

    def test_growth_from_queries(self):
        payload, _ = _run(queries=[_query(growth=12.5)])
        self.assertEqual(payload["topic_stats"][0]["growth"], 12.5)
        self.assertEqual(payload["topic_stats"][0]["growth_state"], "up")

    def test_growth_computed_from_entries(self):
        # queries 无 growth：话题级 E=55 对比条目 e_prev 给出的历史基准 40
        # → (55-40)/40*100 = 37.5（旧口径用单条 e=50 现算 25.0 已废）
        payload, _ = _run(queries=[_query()])
        stat = payload["topic_stats"][0]
        self.assertEqual(stat["e"], 55.0)
        self.assertEqual(stat["baseline_e"], 40.0)
        self.assertEqual(stat["growth"], 37.5)
        self.assertEqual(stat["growth_state"], "up")

    def test_growth_e_prev_none_is_no_baseline(self):
        # 无历史基准（e_prev 缺失）→ growth=None 且 growth_state=no_baseline（不再假装 0%）
        payload, _ = _run(entries=[_entry(id=101, e_score=50.0, e_prev=None)])
        stat = payload["topic_stats"][0]
        self.assertIsNone(stat["growth"])
        self.assertEqual(stat["growth_state"], "no_baseline")
        self.assertIsNone(stat["baseline_e"])

    def test_growth_e_none_is_unknown(self):
        # 本轮 E 缺失（query.e 与条目 e_score 都无）→ growth=None 且 growth_state=unknown
        payload, _ = _run(entries=[_entry(id=101, e_score=None, e_prev=40.0)],
                          queries=[_query(e=None)])
        stat = payload["topic_stats"][0]
        self.assertIsNone(stat["e"])
        self.assertIsNone(stat["growth"])
        self.assertEqual(stat["growth_state"], "unknown")

    def test_growth_zero_baseline_is_no_baseline_and_flat_is_zero(self):
        # 基准为 0 不可作除数 → growth=None/no_baseline
        payload, _ = _run(queries=[_query(baseline_e=0)])
        stat = payload["topic_stats"][0]
        self.assertIsNone(stat["growth"])
        self.assertEqual(stat["growth_state"], "no_baseline")
        # 本轮与基准持平（55 vs 55）→ 真 0% 仍保留为 growth=0.0 + flat
        payload, _ = _run(queries=[_query(baseline_e=55.0)])
        stat = payload["topic_stats"][0]
        self.assertEqual(stat["growth"], 0.0)
        self.assertEqual(stat["growth_state"], "flat")

    def test_max_risk_level_no_entries(self):
        payload, _ = _run(queries=[_query(id=9, query="空话题", candidates=None)])
        stat = payload["topic_stats"][0]
        self.assertEqual(stat["max_risk_level"], "notice")
        self.assertEqual(stat["top_titles"], [])
        self.assertEqual(stat["candidates"], 0)

    def test_top_titles_order_and_cap(self):
        payload, _ = _run()
        stat = payload["topic_stats"][0]
        # urgent(条目三) > high(条目二/条目五，稳定序) > suspect(条目一)
        self.assertEqual(stat["top_titles"], ["条目三", "条目二", "条目五"])
        self.assertTrue(all(len(t) <= 40 for t in stat["top_titles"]))

    def test_top_titles_long_title_truncated(self):
        payload, _ = _run(entries=[_entry(id=101, title="长" * 60,
                                          risk_level="urgent")])
        titles = payload["topic_stats"][0]["top_titles"]
        self.assertEqual(len(titles), 1)
        self.assertEqual(len(titles[0]), 40)

    def test_highlights_order_and_limit(self):
        many = _entries() + [
            _entry(id=107, title="条目七", risk_level="urgent", e_score=95.0),
            _entry(id=108, title="条目八", risk_level="urgent", e_score=96.0),
        ]
        payload, _ = _run(entries=many)
        highlights = payload["highlights"]
        self.assertEqual(len(highlights), 5)
        # urgent 三条按 E 降序 108(96)>107(95)>103(90)，再 high 60 两条（稳定序）
        self.assertEqual([h["entry_id"] for h in highlights],
                         [108, 107, 103, 102, 105])
        for item in highlights:
            self.assertEqual(set(item), {"entry_id", "title", "risk_level", "e_score",
                                         "verdict_label", "topic_domain"})

    def test_changes_four_keys(self):
        prev = {"id": 6, "candidates": 5, "verified": 3, "degraded": 2}
        payload, _ = _run(prev_scan=prev)
        # 本轮 degraded=0、上轮 2 → -2
        self.assertEqual(payload["changes"],
                         {"prev_scan_id": 6, "candidates_delta": 1,
                          "verified_delta": 1, "degraded_delta": -2})
        # 新 comparison 块：prev 缺 status/queries → 不可比，但旧 changes 四键照旧
        comparison = payload["comparison"]
        self.assertEqual(comparison["schema"], 2)
        self.assertFalse(comparison["available"])
        self.assertEqual(comparison["reason"], "previous_not_comparable")
        self.assertEqual(comparison["metrics"], {})

    def test_changes_empty_without_prev(self):
        payload, _ = _run(prev_scan=None)
        self.assertEqual(payload["changes"], {})
        self.assertFalse(payload["comparison"]["available"])
        self.assertEqual(payload["comparison"]["reason"], "no_previous_scan")
        self.assertFalse(payload["comparison"]["scope_changed"])

    def test_aggregate_gaps_degraded(self):
        payload, _ = _run(counters=dict(COUNTERS, degraded=1))
        self.assertIn("本轮有 1 次降级", payload["gaps"])

    def test_aggregate_gaps_unverified(self):
        payload, _ = _run()
        self.assertIn("本轮 6 条候选中仅 4 条完成深查，其余 2 条未进入深查",
                      payload["gaps"])


class TestNarrateOk(unittest.TestCase):
    """LLM 正常组织：全字段落值 + 白名单。"""

    def test_ok_all_fields(self):
        payload, stub = _run()
        self.assertEqual(payload["llm_status"], "ok")
        self.assertEqual(payload["report_schema"], 2)
        self.assertEqual(payload["narrative_source"], "llm")
        self.assertEqual(payload["narrative"]["reason_code"], "ok")
        self.assertEqual(payload["narrative"]["status"], "ok")
        self.assertEqual(payload["title"], GOOD_LLM["title"])
        self.assertEqual(payload["summary"], GOOD_LLM["summary"])
        # LLM 成功时 clean 后的 items 统一带 source="llm"
        self.assertEqual(payload["topic_notes"],
                         [{"query": "话题A",
                           "note": GOOD_LLM["topic_notes"][0]["note"],
                           "source": "llm"}])
        self.assertEqual(payload["analysis"],
                         [{"point": GOOD_LLM["analysis"][0]["point"],
                           "entry_ids": [101, 102], "source": "llm"}])
        self.assertEqual(payload["risks"], GOOD_LLM["risks"])
        self.assertEqual(payload["followups"], GOOD_LLM["followups"])
        self.assertEqual(len(stub.calls), 1)
        system, user = stub.calls[0]
        self.assertIn("patrol-report", system)
        self.assertIn("entry_ids 只能来自对应话题传入条目", system)
        self.assertIn("{\"text\":\"...\",\"entry_ids\":[...]}", system)
        self.assertIn("不得六类全留空", system)
        self.assertIn("监控词清单：", user)
        self.assertIn("计数：", user)
        self.assertIn("条目清单", user)
        self.assertIn("[E101]", user)
        self.assertIn("深查：存疑待核实(42)", user)
        self.assertIn("【话题：话题A】", user)
        sections = payload["sections"]
        self.assertEqual(set(sections), {"basic_info", "executive_summary",
                                         "scope_methodology", "core_information",
                                         "insights", "risks_limitations"})
        self.assertEqual(sections["basic_info"]["topics"], ["话题A"])
        self.assertEqual(sections["core_information"]["topics"][0]["query"], "话题A")
        self.assertIn("来源条目记录", sections["core_information"]["topics"][0]["facts"][0]["source_note"])
        self.assertEqual(sections["core_information"]["topics"][0]["opinions"][0]["text"],
                         "当前样本可用于继续观察")
        self.assertEqual(sections["core_information"]["topics"][0]["opinions"][0]["source"],
                         "llm")
        executive = sections["executive_summary"]
        self.assertEqual(executive["summary"], GOOD_LLM["summary"])
        self.assertEqual(executive["main_recommendations"], GOOD_LLM["followups"])
        self.assertEqual(executive["narrative_source"], "llm")
        self.assertEqual(executive["key_findings"], [{
            "query": "话题A", "text": "多条条目涉及同一监控话题",
            "entry_ids": [101, 102], "source": "llm"}])
        topic = sections["core_information"]["topics"][0]
        # 新契约：key_events 过渡期置空，不再复制 facts；事件改由 events（cluster_events）给出
        self.assertEqual(topic["key_events"], [])
        self.assertIsInstance(topic["events"], list)
        self.assertTrue(topic["events"])
        self.assertEqual(set(topic["events"][0]), {
            "event_id", "title", "event_stage", "time_range", "entry_ids",
            "representative_entry_id", "sources", "entry_count", "source_count",
            "risk_level", "e_score", "snippet", "method", "reasons"})
        self.assertEqual(payload["events"], topic["events"])
        self.assertEqual(sections["core_information"]["events"], payload["events"])
        # facts 的原文摘要来自 entry.snippet，而不是 risk_reasons
        fact = topic["facts"][0]
        self.assertEqual(fact["snippet"], _entry()["snippet"])
        self.assertNotIn(fact["snippet"], fact["risk_reasons"])
        self.assertEqual(fact["risk_reasons"], ["热度 E 50/100"])
        self.assertEqual(fact["source_tier"], "media")
        self.assertIn("tier_rank", fact)
        self.assertEqual(sections["insights"]["topics"][0]["trends"][0]["text"],
                         "热度环比上升")
        self.assertEqual(sections["insights"]["topics"][0]["trends"][0]["source"], "llm")

    def test_unknown_entry_id_removed_with_error(self):
        obj = dict(GOOD_LLM)
        obj["analysis"] = [{"point": "技术领域集中出现", "entry_ids": [101, 999]}]
        payload, _ = _run(llm=StubLLM(obj=obj))
        self.assertEqual(payload["llm_status"], "ok")
        self.assertEqual(payload["analysis"][0]["entry_ids"], [101])
        self.assertTrue(any(e["category"] == "unknown_entry_id"
                            for e in payload["errors"]))

    def test_entry_ids_accept_labels_numeric_strings_and_ints(self):
        """模型按 prompt 写 E79，也可能写 79/"79"：统一归一为整数并按话题白名单去重。"""
        queries = [_query(id=1, query="话题A", candidates=2),
                   _query(id=2, query="话题B", e=21, candidates=1)]
        entries = [_entry(id=79, query_id=1, title="A信息一", domain="a.example"),
                   _entry(id=80, query_id=1, title="A信息二", domain="a.example"),
                   _entry(id=202, query_id=2, title="B信息", domain="b.example")]
        obj = dict(GOOD_LLM)
        obj["analysis"] = [
            {"point": "标签、字符串与整数引用都被接受并去重",
             "entry_ids": ["E79", "e80", "79", 80]},
            {"point": "顶层 analysis 可按本轮白名单引用另一话题条目",
             "entry_ids": ["E202", 202]},
        ]
        obj["topic_reports"] = [
            {"query": "话题A", "conclusion": "A观察",
             "entry_ids": ["E79", 79, "80", "e202"],
             "key_findings": [{"text": "A发现", "entry_ids": ["E79", "E79", "E202"]}],
             "opinions": [{"text": "A观点", "entry_ids": ["E80"]}],
             "trends": [{"text": "A趋势", "entry_ids": ["E79"]}]},
            {"query": "话题B", "conclusion": "B观察", "entry_ids": [202],
             "key_findings": [{"text": "B发现", "entry_ids": ["E202"]}]},
        ]
        payload, _ = _run(entries=entries, queries=queries, llm=StubLLM(obj=obj))
        self.assertEqual(payload["llm_status"], "ok")
        self.assertEqual(payload["analysis"][0]["entry_ids"], [79, 80])
        self.assertEqual(payload["analysis"][1]["entry_ids"], [202])
        sections = payload["sections"]
        self.assertEqual(sections["executive_summary"]["core_conclusions"], [
            {"query": "话题A", "text": "A观察", "entry_ids": [79, 80], "source": "llm"},
            {"query": "话题B", "text": "B观察", "entry_ids": [202], "source": "llm"},
        ])
        self.assertEqual(sections["executive_summary"]["key_findings"], [
            {"query": "话题A", "text": "A发现", "entry_ids": [79], "source": "llm"},
            {"query": "话题B", "text": "B发现", "entry_ids": [202], "source": "llm"},
        ])
        self.assertEqual(
            sections["core_information"]["topics"][0]["opinions"],
            [{"text": "A观点", "entry_ids": [80], "source": "llm"}])
        insights = sections["insights"]["topics"]
        self.assertEqual([row["query"] for row in insights], ["话题A", "话题B"])
        self.assertEqual(insights[0]["trends"],
                         [{"text": "A趋势", "entry_ids": [79], "source": "llm"}])
        # 跨话题引用仍然被拒绝（话题A 的 entry_ids 与 key_findings 各一次 E202）
        unknown = [e["detail"] for e in payload["errors"]
                   if e["category"] == "unknown_entry_id"]
        self.assertEqual(len(unknown), 2)
        self.assertTrue(all("202" in detail for detail in unknown))

    def test_unknown_or_malformed_entry_id_refs_still_rejected(self):
        """非法形状、未知/越界 id 仍移除并记 unknown_entry_id；合法写法去重。"""
        obj = dict(GOOD_LLM)
        obj["topic_reports"] = []
        obj["analysis"] = [{"point": "越界与坏形状引用",
                            "entry_ids": ["E999", "799", "E79x", "E", "", None,
                                          True, 79.5, 79, "E79", "79"]}]
        payload, _ = _run(entries=[_entry(id=79)], queries=[_query(candidates=1)],
                          llm=StubLLM(obj=obj))
        self.assertEqual(payload["llm_status"], "ok")
        self.assertEqual(payload["analysis"][0]["entry_ids"], [79])
        unknown = [e for e in payload["errors"]
                   if e["category"] == "unknown_entry_id"]
        self.assertEqual(len(unknown), 8)

    def test_six_insight_categories_keep_text_and_entry_ids_shape(self):
        obj = dict(GOOD_LLM)
        base = GOOD_LLM["topic_reports"][0]
        obj["topic_reports"] = [dict(
            base,
            trends=[{"text": "热度环比上升", "entry_ids": ["E101"]}],
            comparisons=[{"text": "两条来源记录表述不同", "entry_ids": [102]}],
            causes=[{"text": "多条记录同期出现推高热度", "entry_ids": [101]}],
            impacts=[{"text": "可能扩大传播范围", "entry_ids": [102]}],
            problems=[{"text": "仅 2 条样本且来源单一", "entry_ids": ["E101", 102]}],
            opportunities=[{"text": "可继续跟踪深查结论变化", "entry_ids": [101]}],
        )]
        payload, _ = _run(llm=StubLLM(obj=obj))
        insights = payload["sections"]["insights"]["topics"][0]
        for key in ("trends", "comparisons", "causes", "impacts", "problems",
                    "opportunities"):
            self.assertEqual(len(insights[key]), 1, key)
            # schema v2：六类洞察项统一带 source="llm"（字段形状仍是 {text, entry_ids}）
            self.assertEqual(set(insights[key][0]),
                             {"text", "entry_ids", "source"}, key)
            self.assertEqual(insights[key][0]["source"], "llm", key)
        self.assertEqual(insights["problems"][0]["entry_ids"], [101, 102])
        self.assertEqual(insights["trends"][0],
                         {"text": "热度环比上升", "entry_ids": [101],
                          "source": "llm"})

    def test_unknown_query_note_dropped_with_error(self):
        obj = dict(GOOD_LLM)
        obj["topic_notes"] = [{"query": "不在清单的话题", "note": "观察"}]
        payload, _ = _run(llm=StubLLM(obj=obj))
        self.assertEqual(payload["topic_notes"], [])
        self.assertTrue(any(e["category"] == "unknown_query"
                            for e in payload["errors"]))

    def test_topic_reports_separate_topics_and_scope_entry_ids(self):
        queries = [_query(id=1, query="话题A"),
                   _query(id=2, query="话题B", e=21, growth=8.5, candidates=1)]
        entries = [_entry(id=101, query_id=1, title="A信息", domain="a.example"),
                   _entry(id=202, query_id=2, title="B信息", domain="b.example",
                          risk_level="urgent")]
        obj = dict(GOOD_LLM)
        obj["topic_reports"] = [
            {"query": "话题A", "conclusion": "A观察", "entry_ids": [101, 202],
             "key_findings": [{"text": "A发现", "entry_ids": [101, 202]}]},
            {"query": "话题B", "conclusion": "B观察", "entry_ids": [202],
             "key_findings": [{"text": "B发现", "entry_ids": [202]}]},
        ]
        payload, stub = _run(entries=entries, queries=queries, llm=StubLLM(obj=obj),
                             prev_scan={"id": 6, "candidates": 1,
                                        "verified": 0, "degraded": 1})
        sections = payload["sections"]
        core = sections["core_information"]["topics"]
        self.assertEqual([t["query"] for t in core], ["话题A", "话题B"])
        self.assertEqual([f["title"] for f in core[0]["facts"]], ["A信息"])
        self.assertEqual([f["title"] for f in core[1]["facts"]], ["B信息"])
        # 话题 metrics 新契约：E/growth 为话题级；candidates=该话题新增落库数（len(group)），
        # hits=query.hits（旧 runner 用 query.candidates 即 kept 数）；verification 由条目推导
        metrics_a = core[0]["metrics"]
        self.assertEqual(set(metrics_a), {
            "e", "e_scope", "e_basis", "growth_percent", "growth_state", "baseline_e",
            "baseline_scan_id", "candidates", "hits", "existing_url_hits", "verified",
            "with_claim", "deep", "max_risk_level", "risk_scope", "risk_distribution"})
        self.assertEqual(metrics_a["e"], 55.0)
        self.assertEqual(metrics_a["e_scope"], "topic")
        self.assertEqual(metrics_a["e_basis"], {
            "x": None, "y": None, "z": None, "quality": "estimated", "estimated": True})
        self.assertEqual(metrics_a["growth_percent"], 37.5)
        self.assertEqual(metrics_a["growth_state"], "up")
        self.assertEqual(metrics_a["baseline_e"], 40.0)
        self.assertIsNone(metrics_a["baseline_scan_id"])
        self.assertEqual(metrics_a["candidates"], 1)   # 话题 A 实际新增条目只有 E101
        self.assertEqual(metrics_a["hits"], 6)          # query.candidates=6 视作命中
        self.assertEqual(metrics_a["existing_url_hits"], 5)
        self.assertEqual(metrics_a["verified"], 1)
        self.assertEqual(metrics_a["with_claim"], 1)
        self.assertEqual(metrics_a["deep"]["executed"], 1)
        self.assertEqual(metrics_a["deep"]["completed"], 1)
        self.assertEqual(metrics_a["max_risk_level"], "suspect")
        self.assertEqual(metrics_a["risk_scope"], "topic")
        self.assertEqual(metrics_a["risk_distribution"],
                         {"notice": 0, "suspect": 1, "high": 0, "urgent": 0})
        self.assertEqual(core[1]["metrics"]["growth_percent"], 8.5)
        self.assertEqual(core[1]["metrics"]["growth_state"], "down")
        self.assertEqual(core[1]["metrics"]["max_risk_level"], "urgent")
        self.assertEqual(sections["core_information"]["changes"], {
            "prev_scan_id": 6, "candidates_delta": 5,
            "verified_delta": 4, "degraded_delta": -1,
        })
        # prev 缺 status/queries → comparison 不可比；旧 changes 数值不受影响
        self.assertEqual(sections["core_information"]["comparison"]["reason"],
                         "previous_not_comparable")
        self.assertEqual(sections["executive_summary"]["core_conclusions"], [
            {"query": "话题A", "text": "A观察", "entry_ids": [101], "source": "llm"},
            {"query": "话题B", "text": "B观察", "entry_ids": [202], "source": "llm"},
        ])
        self.assertEqual(sections["executive_summary"]["key_findings"], [
            {"query": "话题A", "text": "A发现", "entry_ids": [101], "source": "llm"},
            {"query": "话题B", "text": "B发现", "entry_ids": [202], "source": "llm"},
        ])
        # 过渡期 key_events 置空（不再复制 facts）；话题事件由 events 承载
        self.assertEqual(core[0]["key_events"], [])
        self.assertEqual(core[1]["key_events"], [])
        self.assertEqual([e["entry_ids"] for e in core[0]["events"]], [[101]])
        self.assertEqual([e["entry_ids"] for e in core[1]["events"]], [[202]])
        self.assertTrue(any(e["category"] == "unknown_entry_id" for e in payload["errors"]))
        user = stub.calls[0][1]
        self.assertLess(user.index("【话题：话题A】"), user.index("[E101]"))
        self.assertLess(user.index("【话题：话题B】"), user.index("[E202]"))

    def test_entries_for_unknown_query_are_excluded_without_leaking_text(self):
        queries = [_query(id=1, query="话题A", candidates=1)]
        entries = [
            _entry(id=101, query_id=1, title="有效话题记录", domain="valid.example",
                   discovered_at="2026-11-24T10:00:00+08:00", risk_level="suspect"),
            _entry(id=909, query_id=999, title="未知话题外部标题秘密", domain="secret.example",
                   discovered_at="2099-01-01T00:00:00+00:00", risk_level="urgent",
                   snippet="未知话题外部摘要秘密"),
        ]
        payload, stub = _run(entries=entries, queries=queries)

        self.assertEqual(payload["counts"]["risk"],
                         {"notice": 0, "suspect": 1, "high": 0, "urgent": 0})
        self.assertEqual([row["entry_id"] for row in payload["highlights"]], [101])
        sections = payload["sections"]
        self.assertEqual(sections["scope_methodology"]["sources"], ["valid.example"])
        self.assertEqual(sections["scope_methodology"]["time_range"], {
            "start": "2026-11-24T10:00:00+08:00",
            "end": "2026-11-24T10:00:00+08:00",
        })
        facts = sections["core_information"]["topics"][0]["facts"]
        self.assertEqual([fact["title"] for fact in facts], ["有效话题记录"])
        diagnostic = next(error for error in payload["errors"]
                          if error["category"] == "entry_unknown_query")
        self.assertEqual(diagnostic["detail"], "1 条目引用了当前清单外的话题，已排除")
        self.assertIn("1 条目因话题归属不在当前清单中已排除", payload["gaps"])
        rendered = repr(payload) + repr(stub.calls)
        for secret in ("未知话题外部标题秘密", "secret.example", "未知话题外部摘要秘密",
                       "2099-01-01"):
            self.assertNotIn(secret, rendered)

    def test_report_sections_missing_scope_is_explicit(self):
        payload, _ = _run(entries=[_entry(id=1, domain="", discovered_at="",
                                          e_score=None, e_prev=None)],
                          queries=[_query(e=None, growth=None, candidates=None)],
                          llm=StubLLM(obj=None, err="model unavailable"))
        sections = payload["sections"]
        self.assertEqual(sections["scope_methodology"]["sources"], ["未提供"])
        self.assertEqual(sections["scope_methodology"]["time_range"],
                         {"start": "未提供", "end": "未提供"})
        self.assertIn("未提供", " ".join(sections["risks_limitations"]["scope_limitations"]))
        scope = sections["scope_methodology"]
        # 新契约：time_range 保留为 publication_span 的旧别名；缺失/无效时两者均显式不可用
        self.assertEqual(scope["publication_span"], {
            "start": "未提供", "end": "未提供", "basis": "published_at",
            "available": False, "covered": 0, "total": 1})
        self.assertEqual(scope["discovery_span"], {
            "start": "未提供", "end": "未提供", "basis": "first_seen_at",
            "available": False, "new_this_scan": 1})
        self.assertTrue(any("时间范围未提供" in item
                            for item in sections["risks_limitations"]["scope_limitations"]))
        self.assertTrue(any("时间范围未提供" in gap
                            for gap in sections["risks_limitations"]["data_gaps"]))
        metrics = sections["core_information"]["topics"][0]["metrics"]
        self.assertEqual(metrics["e"], "未提供")
        # 新契约：growth_percent 允许 None（缺失不再伪造 "未提供"/0%），用 growth_state 说明
        self.assertIsNone(metrics["growth_percent"])
        self.assertEqual(metrics["growth_state"], "no_baseline")
        self.assertEqual(metrics["e_scope"], "topic")
        self.assertEqual(payload["llm_status"], "unavailable")
        self.assertEqual(payload["narrative"]["reason_code"], "llm_unavailable")
        self.assertEqual(payload["narrative_source"], "code_fallback")

    def test_time_range_uses_iso_instants_not_lexical_order(self):
        entries = [_entry(id=1, discovered_at="2026-01-01T10:00:00+05:00"),
                   _entry(id=2, discovered_at="2026-01-01T06:00:00Z")]
        payload, _ = _run(entries=entries)
        scope = payload["sections"]["scope_methodology"]
        self.assertEqual(scope["time_range"],
                         {"start": "2026-01-01T10:00:00+05:00",
                          "end": "2026-01-01T06:00:00Z"})
        # time_range 是 publication_span（basis=published_at）的旧别名
        self.assertEqual(scope["publication_span"], {
            "start": "2026-01-01T10:00:00+05:00",
            "end": "2026-01-01T06:00:00Z",
            "basis": "published_at", "available": True, "covered": 2, "total": 2})

    def test_time_range_invalid_or_mixed_timezone_is_unavailable(self):
        for timestamps in (("not-a-date", "2026-01-01T06:00:00Z"),
                           ("2026-01-01T06:00:00", "2026-01-01T06:00:00Z")):
            with self.subTest(timestamps=timestamps):
                entries = [_entry(id=i + 1, discovered_at=stamp)
                           for i, stamp in enumerate(timestamps)]
                payload, _ = _run(entries=entries)
                sections = payload["sections"]
                scope = sections["scope_methodology"]
                self.assertEqual(scope["time_range"],
                                 {"start": "未提供", "end": "未提供"})
                self.assertFalse(scope["publication_span"]["available"])
                self.assertEqual(scope["publication_span"]["total"], 2)
                self.assertGreaterEqual(scope["publication_span"]["covered"], 1)
                # 新文案：时间范围未提供（发布跨度不可用）
                self.assertTrue(any("时间范围未提供" in item
                                    for item in sections["risks_limitations"]["scope_limitations"]))
                self.assertTrue(any("时间范围未提供" in item
                                    for item in sections["risks_limitations"]["data_gaps"]))

    def test_entry_without_id_placeholder_not_whitelisted(self):
        entries = [_entry(id=101, title="落库条目"), _entry(title="未落库条目")]
        obj = dict(GOOD_LLM)
        obj["analysis"] = [{"point": "两条条目并列观察", "entry_ids": [101, 2]}]
        stub = StubLLM(obj=obj)
        payload, _ = _run(entries=entries, llm=stub)
        user = stub.calls[0][1]
        self.assertIn("[E101]", user)
        self.assertIn("[E2(未落库)]", user)
        # 序号 2 只是占位、不进白名单 → 移除并记 error
        self.assertEqual(payload["analysis"][0]["entry_ids"], [101])
        self.assertTrue(any(e["category"] == "unknown_entry_id"
                            for e in payload["errors"]))


class TestSafetyGate(unittest.TestCase):
    """安全闸：真假判定词 / 过度断言 / URL 命中即整条丢弃并记 error。"""

    def test_point_truth_verdict_dropped(self):
        obj = dict(GOOD_LLM)
        obj["analysis"] = [{"point": "该事件是真的，多源口径一致", "entry_ids": [101]}]
        payload, _ = _run(llm=StubLLM(obj=obj))
        self.assertEqual(payload["analysis"], [])
        self.assertTrue(any(e["category"] == "unsafe_text" for e in payload["errors"]))

    def test_point_overclaim_dropped(self):
        obj = dict(GOOD_LLM)
        obj["analysis"] = [{"point": "这足以说明风险已经很大", "entry_ids": [101]}]
        payload, _ = _run(llm=StubLLM(obj=obj))
        self.assertEqual(payload["analysis"], [])
        self.assertTrue(any(e["category"] == "unsafe_text" for e in payload["errors"]))

    def test_summary_with_url_dropped(self):
        obj = dict(GOOD_LLM)
        obj["summary"] = "详见 https://evil.example/report"
        payload, _ = _run(llm=StubLLM(obj=obj))
        self.assertNotIn("https://", payload["summary"])
        self.assertTrue(payload["summary"].startswith("本轮巡检覆盖"))
        self.assertTrue(any(e["category"] == "unsafe_text" for e in payload["errors"]))
        # 其他字段照常落值，状态仍按"模型正常组织"记账
        self.assertEqual(payload["llm_status"], "ok")
        self.assertEqual(payload["title"], GOOD_LLM["title"])


class TestTruncation(unittest.TestCase):
    """截断上限：title 80 / summary 600 / note 300 / point 400 / risks 600 / followup 120。"""

    def test_title_and_summary_truncated(self):
        obj = dict(GOOD_LLM)
        obj["title"] = "标" * 200
        obj["summary"] = "摘" * 1000
        payload, _ = _run(llm=StubLLM(obj=obj))
        self.assertEqual(len(payload["title"]), 80)
        self.assertEqual(len(payload["summary"]), 600)

    def test_note_point_risks_followup_truncated(self):
        obj = dict(GOOD_LLM)
        obj["topic_notes"] = [{"query": "话题A", "note": "观" * 500}]
        obj["analysis"] = [{"point": "析" * 500, "entry_ids": [101]}]
        obj["risks"] = "险" * 900
        obj["followups"] = ["做" * 300]
        payload, _ = _run(llm=StubLLM(obj=obj))
        self.assertEqual(len(payload["topic_notes"][0]["note"]), 300)
        self.assertEqual(len(payload["analysis"][0]["point"]), 400)
        self.assertEqual(len(payload["risks"]), 600)
        self.assertEqual(payload["followups"], ["做" * 120])

    def test_followups_capped_at_five(self):
        obj = dict(GOOD_LLM)
        obj["followups"] = [f"建议{idx}" for idx in range(8)]
        payload, _ = _run(llm=StubLLM(obj=obj))
        self.assertEqual(len(payload["followups"]), 5)


class TestDegradation(unittest.TestCase):
    """降级出口：前置门零调用；LLM 失败记 error + gaps，不外抛。"""

    def test_disabled_zero_calls(self):
        payload, stub = _run(rules={"enabled": False})
        self.assertEqual(payload["llm_status"], "disabled")
        self.assertEqual(stub.calls, [])
        self.assertTrue(any("报告功能未启用" in g for g in payload["gaps"]))
        # 代码汇总不受影响
        self.assertEqual(payload["counts"]["candidates"], 6)
        self.assertTrue(payload["title"].startswith("第 7 轮"))

    def test_empty_entries_zero_calls(self):
        payload, stub = _run(entries=[])
        self.assertEqual(payload["llm_status"], "skipped_empty")
        self.assertEqual(stub.calls, [])

    def test_cancelled_zero_calls(self):
        probed = {"n": 0}

        def cancel():
            probed["n"] += 1
            return True

        payload, stub = _run(cancel_check=cancel)
        self.assertEqual(payload["llm_status"], "cancelled")
        self.assertEqual(stub.calls, [])
        self.assertGreaterEqual(probed["n"], 1)

    def test_budget_err(self):
        payload, stub = _run(llm=StubLLM(obj=None, err="llm budget exhausted"))
        self.assertEqual(payload["llm_status"], "budget_exhausted")
        self.assertEqual(len(stub.calls), 1)
        self.assertTrue(any("预算" in g for g in payload["gaps"]))
        self.assertTrue(any(e["category"] == "llm_budget" for e in payload["errors"]))

    def test_chinese_shared_client_deadline_error_is_budget_exhausted(self):
        payload, _ = _run(llm=StubLLM(
            obj=None, err="已超出本次分析的时限预算，未发起调用"))
        self.assertEqual(payload["llm_status"], "budget_exhausted")
        self.assertTrue(any(e["category"] == "llm_budget" for e in payload["errors"]))

    def test_output_budget_error_is_budget_exhausted(self):
        """思考过程吃光输出预算（finish_reason=length）→ budget_exhausted，不是解析失败。"""
        payload, _ = _run(llm=StubLLM(
            obj=None,
            err="模型输出预算耗尽，仅返回思考过程（finish_reason=length；"
                "请提高 max_tokens 或降低推理档位）"))
        self.assertEqual(payload["llm_status"], "budget_exhausted")
        budget = [e for e in payload["errors"] if e["category"] == "llm_budget"]
        self.assertEqual(len(budget), 1)
        self.assertIn("预算耗尽", budget[0]["detail"])
        self.assertFalse(any(e["category"] in ("llm_bad_output", "llm_unavailable")
                             for e in payload["errors"]))
        self.assertTrue(any("预算已用尽" in g for g in payload["gaps"]))

    def test_parse_failure_is_error_bad_output_not_unavailable(self):
        """模型有响应但正文不可用：诚实记 error + llm_bad_output，不写“模型不可用”。

        纯输出层失败同 deadline 重试 1 次（默认 max_parse_retries=1）：2 次调用、2 条 error；
        reason_code 按 err 文本细分（解析失败 / 仅思考）。
        """
        cases = (
            ("模型返回无法解析的JSON", "llm_parse_error"),
            ("模型未返回可用 JSON", "llm_parse_error"),
            ("模型未返回正文（可能 max_tokens 不足或仅返回思考过程）",
             "llm_reasoning_only"),
        )
        for err, reason_code in cases:
            with self.subTest(err=err):
                payload, stub = _run(llm=StubLLM(obj=None, err=err))
                self.assertEqual(len(stub.calls), 2)
                self.assertEqual(payload["llm_status"], "error")
                self.assertEqual(payload["narrative"]["status"], "error")
                self.assertEqual(payload["narrative"]["reason_code"], reason_code)
                self.assertEqual(payload["narrative"]["attempts"], 2)
                self.assertEqual(payload["narrative_source"], "code_fallback")
                bad = [e for e in payload["errors"]
                       if e["category"] == "llm_bad_output"]
                self.assertEqual(len(bad), 2)
                self.assertTrue(all(e["stage"] == "report" for e in bad))
                self.assertEqual([e["detail"] for e in bad],
                                 ["模型输出无法解析：" + err] * 2)
                self.assertFalse(any(e["category"] == "llm_unavailable"
                                     for e in payload["errors"]))
                self.assertEqual(
                    payload["gaps"].count("本轮未生成叙述性报告：模型输出无法解析"), 1)
                self.assertFalse(any("模型不可用" in g for g in payload["gaps"]))
                # 代码汇总与兜底标题/摘要照常
                self.assertEqual(payload["title"], "第 7 轮巡检报告")
                self.assertTrue(payload["summary"].startswith("本轮巡检覆盖"))
                self.assertEqual(payload["counts"]["candidates"], 6)

    def test_api_failure_mixed_with_empty_content_stays_unavailable(self):
        """汇总错误里含真实 API 失败时保持 unavailable，不误归为输出解析失败；不重试。"""
        err = ("longcat: API 调用失败: HTTP 503 Service Unavailable；"
               "openai: 模型未返回正文（可能 max_tokens 不足或仅返回思考过程）")
        payload, stub = _run(llm=StubLLM(obj=None, err=err))
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(payload["llm_status"], "unavailable")
        self.assertEqual(payload["narrative"]["status"], "unavailable")
        self.assertEqual(payload["narrative"]["reason_code"], "llm_http_error")
        self.assertEqual(payload["narrative"]["attempts"], 1)
        self.assertEqual(payload["narrative_source"], "code_fallback")
        errors = payload["errors"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["category"], "llm_unavailable")
        self.assertTrue(errors[0]["detail"].startswith("模型不可用："))
        self.assertIn("本轮未生成叙述性报告：模型不可用", payload["gaps"])

    def test_503_error_remains_unavailable(self):
        stub = StubLLM(obj=None, err="API 调用失败: HTTP 503 Service Unavailable")
        payload, _ = _run(llm=stub)
        self.assertEqual(payload["llm_status"], "unavailable")
        self.assertTrue(any(e["category"] == "llm_unavailable" for e in payload["errors"]))
        self.assertTrue(any("模型不可用" in g for g in payload["gaps"]))
        # 新 narrative：503 细分为 llm_http_error；HTTP 类错误不重试
        self.assertEqual(payload["narrative"]["reason_code"], "llm_http_error")
        self.assertEqual(payload["narrative"]["reason_text"], "模型服务 HTTP 调用失败")
        self.assertEqual(payload["narrative"]["status"], "unavailable")
        self.assertEqual(payload["narrative"]["attempts"], 1)
        self.assertEqual(len(stub.calls), 1)

    def test_other_err_unavailable(self):
        payload, stub = _run(llm=StubLLM(obj=None, err="boom"))
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(payload["llm_status"], "unavailable")
        self.assertEqual(payload["narrative"]["status"], "unavailable")
        self.assertEqual(payload["narrative"]["reason_code"], "llm_unavailable")
        self.assertEqual(payload["narrative"]["attempts"], 1)
        self.assertEqual(payload["narrative_source"], "code_fallback")
        errors = payload["errors"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["category"], "llm_unavailable")
        self.assertTrue(errors[0]["detail"].startswith("模型不可用："))
        self.assertIn("本轮未生成叙述性报告：模型不可用", payload["gaps"])

    def test_list_return_unavailable(self):
        payload, stub = _run(llm=StubLLM(obj=[1, 2, 3], err=""))
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(payload["llm_status"], "unavailable")
        self.assertEqual(payload["narrative"]["status"], "unavailable")
        self.assertEqual(payload["narrative"]["reason_code"], "llm_parse_error")
        self.assertEqual(payload["narrative"]["attempts"], 1)
        self.assertEqual(payload["narrative_source"], "code_fallback")
        self.assertEqual(len(payload["errors"]), 1)
        self.assertEqual(payload["errors"][0]["category"], "llm_bad_shape")
        self.assertIn("本轮未生成叙述性报告：模型返回形状不符", payload["gaps"])

    def test_missing_all_keys_unavailable(self):
        payload, stub = _run(llm=StubLLM(obj={"foo": "bar"}, err=""))
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(payload["llm_status"], "unavailable")
        self.assertEqual(payload["narrative"]["status"], "unavailable")
        self.assertEqual(payload["narrative"]["reason_code"], "llm_unavailable")
        self.assertEqual(payload["narrative"]["attempts"], 1)
        self.assertEqual(payload["narrative_source"], "code_fallback")
        errors = payload["errors"]
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["category"], "llm_no_keys")
        self.assertIn("缺少全部关键键", errors[0]["detail"])
        self.assertIn("本轮未生成叙述性报告：模型返回缺少关键字段", payload["gaps"])

    def test_exception_is_error_and_no_raise(self):
        payload, stub = _run(llm=StubLLM(exc=RuntimeError("boom")))
        self.assertEqual(payload["llm_status"], "error")
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(payload["narrative"]["status"], "error")
        self.assertEqual(payload["narrative"]["reason_code"], "llm_exception")
        self.assertEqual(payload["narrative"]["attempts"], 1)
        self.assertEqual(payload["narrative_source"], "code_fallback")
        self.assertTrue(any(e["category"] == "llm_exception" for e in payload["errors"]))
        self.assertIn("本轮未生成叙述性报告：模型调用异常", payload["gaps"])
        # title/summary 代码兜底
        self.assertEqual(payload["title"], "第 7 轮巡检报告")
        self.assertTrue(payload["summary"].startswith("本轮巡检覆盖"))

    def test_fallback_summary_and_counts_complete(self):
        payload, _ = _run(llm=StubLLM(obj=None, err="boom"))
        self.assertEqual(payload["title"], "第 7 轮巡检报告")
        self.assertIn("6 条候选", payload["summary"])
        self.assertIn("高危 2 条", payload["summary"])
        self.assertIn("紧急 1 条", payload["summary"])
        self.assertEqual(payload["counts"]["risk"]["urgent"], 1)
        self.assertEqual(payload["counts"]["verdicts"]["高风险谣言"], 2)

    def test_fallback_topic_reports_non_empty_with_sources(self):
        """LLM 不可用：代码兜底生成完整六段 topic_reports，全部标 code_fallback。"""
        payload, _ = _run(llm=StubLLM(obj=None, err="boom"))
        self.assertEqual(payload["llm_status"], "unavailable")
        self.assertEqual(payload["narrative_source"], "code_fallback")
        self.assertEqual(payload["sections"]["executive_summary"]["narrative_source"],
                         "code_fallback")
        topic = payload["sections"]["core_information"]["topics"][0]
        self.assertTrue(topic["opinions"])
        self.assertTrue(all(o["source"] == "code_fallback" for o in topic["opinions"]))
        executive = payload["sections"]["executive_summary"]
        self.assertTrue(executive["core_conclusions"])
        self.assertTrue(all(c["source"] == "code_fallback"
                            for c in executive["core_conclusions"]))
        self.assertTrue(executive["key_findings"])
        self.assertTrue(all(f["source"] == "code_fallback"
                            for f in executive["key_findings"]))
        insight = payload["sections"]["insights"]["topics"][0]
        for dim in ("trends", "comparisons", "problems"):
            self.assertTrue(insight[dim], dim)
            self.assertTrue(all(i["source"] == "code_fallback" for i in insight[dim]))
        for dim in ("causes", "impacts", "opportunities"):
            self.assertEqual(insight[dim], [])
        self.assertTrue(payload["followups"])
        self.assertLessEqual(len(payload["followups"]), 3)
        self.assertTrue(any("未深查候选" in f for f in payload["followups"]))
        self.assertTrue(any(n["code"] == "narrative_unavailable"
                            for n in payload["notices"]))
        self.assertEqual(payload["narrative"]["status"], "unavailable")
        self.assertEqual(payload["narrative"]["impact"],
                         "仅影响 LLM 叙述字段；计数、条目与来源事实仍为代码汇总")

    def test_truncated_output_retries_once_then_falls_back(self):
        """finish_reason=length：同 deadline 内重试 1 次（带纠正提示），仍失败 → error + 兜底。"""
        err = "模型返回无法解析的JSON（finish_reason=length，输出疑似被截断，content_len=900）"
        stub = StubLLM(obj=None, err=err)
        payload, _ = _run(llm=stub)
        self.assertEqual(len(stub.calls), 2)
        self.assertIn("上次输出无法解析/被截断", stub.calls[1][1])
        self.assertNotIn("上次输出无法解析/被截断", stub.calls[0][1])
        self.assertEqual(payload["llm_status"], "error")
        self.assertEqual(payload["narrative"]["reason_code"], "llm_truncated")
        self.assertEqual(payload["narrative"]["status"], "error")
        self.assertEqual(payload["narrative"]["attempts"], 2)
        self.assertEqual(payload["narrative_source"], "code_fallback")
        bad = [e for e in payload["errors"] if e["category"] == "llm_bad_output"]
        self.assertEqual(len(bad), 2)
        self.assertEqual([e["detail"] for e in bad],
                         ["模型输出无法解析：" + err] * 2)
        self.assertTrue(all(e["stage"] == "report" for e in bad))
        self.assertEqual(
            payload["gaps"].count("本轮未生成叙述性报告：模型输出无法解析"), 1)
        self.assertFalse(any(e["category"] == "llm_unavailable"
                             for e in payload["errors"]))
        self.assertTrue(payload["sections"]["executive_summary"]["core_conclusions"])

    def test_parse_error_classification_error(self):
        err = "模型返回无法解析的JSON（content_len=20）"
        payload, stub = _run(llm=StubLLM(obj=None, err=err))
        self.assertEqual(payload["llm_status"], "error")
        self.assertEqual(payload["narrative"]["reason_code"], "llm_parse_error")
        self.assertEqual(payload["narrative"]["status"], "error")
        self.assertEqual(payload["narrative"]["attempts"], 2)
        self.assertEqual(len(stub.calls), 2)
        self.assertEqual(payload["narrative_source"], "code_fallback")
        bad = [e for e in payload["errors"] if e["category"] == "llm_bad_output"]
        self.assertEqual(len(bad), 2)
        self.assertEqual([e["detail"] for e in bad],
                         ["模型输出无法解析：" + err] * 2)
        self.assertFalse(any(e["category"] in ("llm_parse_error", "llm_unavailable")
                             for e in payload["errors"]))
        self.assertEqual(
            payload["gaps"].count("本轮未生成叙述性报告：模型输出无法解析"), 1)

    def test_reasoning_only_classification_error(self):
        err = "模型返回无法解析的JSON（仅返回思考内容，无正文）"
        payload, stub = _run(llm=StubLLM(obj=None, err=err))
        self.assertEqual(payload["llm_status"], "error")
        self.assertEqual(payload["narrative"]["reason_code"], "llm_reasoning_only")
        self.assertEqual(payload["narrative"]["status"], "error")
        self.assertEqual(payload["narrative"]["attempts"], 2)
        self.assertEqual(len(stub.calls), 2)
        self.assertEqual(payload["narrative_source"], "code_fallback")
        bad = [e for e in payload["errors"] if e["category"] == "llm_bad_output"]
        self.assertEqual(len(bad), 2)
        self.assertEqual([e["detail"] for e in bad],
                         ["模型输出无法解析：" + err] * 2)
        self.assertFalse(any(e["category"] in ("llm_reasoning_only", "llm_unavailable")
                             for e in payload["errors"]))
        self.assertEqual(
            payload["gaps"].count("本轮未生成叙述性报告：模型输出无法解析"), 1)

    def test_unexpected_exception_never_raises(self):
        """build 主体意外异常 → 兜底出口（合法空结果 + 如实标注）。"""
        import mylocalai.platform.report.pipeline as pipeline
        original = pipeline._counts

        def _boom(*_args, **_kw):
            raise RuntimeError("炸")

        pipeline._counts = _boom
        try:
            payload, _ = _run()
        finally:
            pipeline._counts = original
        self.assertEqual(set(payload), PAYLOAD_KEYS)
        self.assertEqual(payload["llm_status"], "error")
        self.assertTrue(any(e["category"] == "unexpected_exception"
                            for e in payload["errors"]))
        self.assertTrue(any("未预期异常" in g for g in payload["gaps"]))


class TestUserTextCaps(unittest.TestCase):
    """max_entries / max_chars_per_entry 生效（stub 记录 user 文本）。"""

    def test_max_entries_and_chars(self):
        stub = StubLLM(obj=GOOD_LLM)
        payload, _ = _run(rules={"max_entries": 2, "max_chars_per_entry": 60}, llm=stub)
        self.assertEqual(payload["llm_status"], "ok")
        user = stub.calls[0][1]
        entry_lines = [ln for ln in user.splitlines() if ln.startswith("[E")]
        self.assertEqual(len(entry_lines), 2)
        for line in entry_lines:
            self.assertLessEqual(len(line), 60)
        self.assertIn("（仅展示前 2 条，共 6 条；未展示条目不得推断）", user)


class TestBadInputs(unittest.TestCase):
    """坏输入不外抛、有合法形状、如实记 error。"""

    def test_entries_not_list(self):
        payload, _ = _run(entries="not-a-list")
        self.assertEqual(set(payload), PAYLOAD_KEYS)
        self.assertEqual(payload["llm_status"], "skipped_empty")
        self.assertTrue(any(e["category"] == "bad_entries" for e in payload["errors"]))

    def test_counters_none(self):
        # None = "没带记账"（合法缺席，同 prev_scan=None 口径）：不外抛、形状合法。
        # queries 兜底 len(queries)；新契约下 candidates/new_candidates 按条目数兜底
        # （与 deep 计数同源，不再记 0）；缺 deduped → 0。
        payload, _ = _run(counters=None)
        self.assertEqual(set(payload), PAYLOAD_KEYS)
        self.assertEqual(payload["counts"]["queries"], 1)
        self.assertEqual(payload["counts"]["candidates"], 6)
        self.assertEqual(payload["counts"]["new_candidates"], 6)
        self.assertEqual(payload["counts"]["deduped"], 0)
        self.assertEqual(payload["counts"]["risk"]["notice"], 2)

    def test_queries_not_list(self):
        payload, _ = _run(queries="bad")
        self.assertEqual(payload["topic_stats"], [])
        self.assertTrue(any(e["category"] == "bad_queries" for e in payload["errors"]))

    def test_entry_missing_fields(self):
        payload, _ = _run(entries=[{"query_id": 1}, {"query_id": 1, "title": "只有标题"}])
        self.assertEqual(set(payload), PAYLOAD_KEYS)
        self.assertEqual(payload["counts"]["risk"]["notice"], 2)
        self.assertIsNone(payload["highlights"][0]["entry_id"])
        self.assertEqual(payload["topic_stats"][0]["top_titles"], ["只有标题"])

    def test_bad_scan_id(self):
        # LLM 也降级，才能看到代码兜底标题里的 scan_id
        payload, _ = _run(scan_id="abc", llm=StubLLM(obj=None, err="boom"))
        self.assertEqual(payload["scan_id"], 0)
        self.assertTrue(any(e["category"] == "bad_scan_id" for e in payload["errors"]))
        self.assertEqual(payload["title"], "第 0 轮巡检报告")

    def test_bad_prev_scan(self):
        payload, _ = _run(prev_scan="上一轮")
        self.assertEqual(payload["changes"], {})
        self.assertIn("sections", payload)
        self.assertEqual(payload["sections"]["basic_info"]["topics"], ["话题A"])
        self.assertTrue(any(e["category"] == "bad_prev_scan" for e in payload["errors"]))

    def test_warnings_merged_into_gaps(self):
        payload, _ = _run(warnings=["源 A 降级", "", None])
        self.assertIn("巡检告警：源 A 降级", payload["gaps"])


class TestPayloadShape(unittest.TestCase):
    """payload 形状冻结 + llm_status 封闭集 + 时钟注入。"""

    def test_shape_and_status_closed_set(self):
        payload, _ = _run()
        self.assertEqual(set(payload), PAYLOAD_KEYS)
        self.assertEqual(payload["report_schema"], 2)
        self.assertIn(payload["llm_status"], REPORT_LLM_STATUSES)
        self.assertEqual(payload["narrative_source"], "llm")
        self.assertEqual(set(payload["counts"]),
                         {"queries", "candidates", "verified", "deduped", "degraded",
                          "risk", "verdicts", "domains",
                          # schema 2 additive
                          "candidate_hits", "existing_url_hits", "new_candidates",
                          "batch_url_deduped", "fingerprint_deduped", "event_clusters",
                          "event_merged_entries", "deep", "degraded_by_stage"})
        self.assertEqual(set(payload["counts"]["risk"]),
                         {"notice", "suspect", "high", "urgent"})
        self.assertEqual(set(payload["counts"]["deep"]), {
            "triggered", "attempted", "executed", "completed", "degraded",
            "timeout_with_label", "failed", "not_triggered", "no_claim",
            "valid_no_claim", "unreliable_no_claim", "with_claim", "risk_hits"})
        self.assertEqual(set(payload["counts"]["degraded_by_stage"]), {
            "provider", "deep_degraded", "deep_failed", "dossier", "query", "scan"})
        self.assertEqual(set(payload["topic_stats"][0]),
                         {"query", "e", "growth", "growth_state", "baseline_e",
                          "baseline_scan_id", "e_basis", "candidates", "hits",
                          "existing_url_hits", "max_risk_level", "top_titles", "deep"})
        # 默认不传 prev_scan → changes 为空对象（首轮不假装有对比）
        self.assertEqual(payload["changes"], {})
        comparison = payload["comparison"]
        self.assertEqual(set(comparison), {
            "schema", "available", "reason", "prev_scan_id", "this_scan_id",
            "prev_status", "this_status", "prev_queries", "this_queries",
            "scope_changed", "comparable", "notes", "metrics"})
        self.assertFalse(comparison["available"])
        self.assertEqual(comparison["reason"], "no_previous_scan")
        self.assertEqual(set(payload["data_quality"]), {
            "status", "degraded_events", "by_stage", "affected_entries",
            "warnings_count", "coverage"})
        self.assertEqual(payload["data_quality"]["status"], "ok")
        self.assertEqual(set(payload["narrative"]), {
            "status", "reason_code", "reason_text", "impact", "attempts"})
        self.assertEqual(payload["narrative"]["reason_code"], "ok")
        self.assertEqual(payload["narrative"]["attempts"], 1)
        self.assertEqual(len(payload["events"]), 6)
        for event in payload["events"]:
            for key in ("event_id", "title", "event_stage", "time_range", "entry_ids",
                        "representative_entry_id", "sources", "entry_count",
                        "source_count", "risk_level", "e_score", "snippet", "method",
                        "reasons"):
                self.assertIn(key, event)
        for item in payload["errors"]:
            self.assertEqual(set(item), {"stage", "category", "detail"})
            self.assertEqual(item["stage"], "report")

    def test_statuses_match_store(self):
        from mylocalai.platform.store import REPORT_LLM_STATUSES as store_statuses
        self.assertEqual(REPORT_LLM_STATUSES, store_statuses)

    def test_clock_injected(self):
        payload, _ = _run(clock=lambda: "2026-11-24T12:00:00+08:00")
        self.assertEqual(payload["as_of"], "2026-11-24T12:00:00+08:00")

    def test_scan_status_passthrough(self):
        payload, _ = _run(scan_status="partial")
        self.assertEqual(payload["scan_status"], "partial")


class TestDefaultLLMFn(unittest.TestCase):
    """缺省 llm_fn：chat_json 适配（注入假模块，不起网络）。"""

    def test_chat_json_adapter(self):
        fake = types.ModuleType("mylocalai.llm.llm_client")
        seen = {}

        def fake_chat_json(system, user, **kw):
            seen["kw"] = kw
            return {"title": "模型标题", "summary": "模型摘要"}, ""

        fake.chat_json = fake_chat_json
        original = sys.modules.get("mylocalai.llm.llm_client")
        sys.modules["mylocalai.llm.llm_client"] = fake
        try:
            report = PatrolReport()
            payload = report.build(scan_id=7, scan_status="completed",
                                   entries=_entries(), queries=[_query()],
                                   counters=COUNTERS)
        finally:
            if original is None:
                sys.modules.pop("mylocalai.llm.llm_client", None)
            else:
                sys.modules["mylocalai.llm.llm_client"] = original
        self.assertEqual(payload["llm_status"], "ok")
        self.assertEqual(payload["title"], "模型标题")
        self.assertEqual(seen["kw"]["temperature"], 0)
        # 默认报告输出预算 1000000；显式 extra_params={} 关闭 reasoning
        self.assertEqual(seen["kw"]["max_tokens"], 1000000)
        self.assertEqual(seen["kw"]["extra_params"], {})
        self.assertEqual(seen["kw"]["namespace"], "platform_report")

    def test_import_failure_returns_unavailable(self):
        """llm_client 模块缺失 → (None, err) → unavailable，不外抛。"""
        fake = types.ModuleType("mylocalai.llm.llm_client")

        def _missing(_system, _user, **_kw):
            raise ImportError("no module")

        fake.chat_json = _missing
        original = sys.modules.get("mylocalai.llm.llm_client")
        sys.modules["mylocalai.llm.llm_client"] = fake
        try:
            payload = PatrolReport().build(scan_id=7, scan_status="completed",
                                           entries=_entries(), queries=[_query()],
                                           counters=COUNTERS)
        finally:
            if original is None:
                sys.modules.pop("mylocalai.llm.llm_client", None)
            else:
                sys.modules["mylocalai.llm.llm_client"] = original
        self.assertEqual(payload["llm_status"], "unavailable")


class TestReportRules(unittest.TestCase):
    """rules.py 的 report 段规整（与 platform_rules.json 同口径）。"""

    def setUp(self):
        self.tmp = TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, data) -> Path:
        path = Path(self.tmp.name) / "rules.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_default_report_section(self):
        self.assertEqual(pr.DEFAULT_RULES["report"],
                         {"enabled": True, "max_llm_calls": 1, "max_entries": 20,
                          "max_chars_per_entry": 300, "deadline_s": 3600,
                          "max_tokens": 1000000, "max_parse_retries": 1})

    def test_package_file_report_valid(self):
        loaded, warnings = pr.load_rules()
        self.assertEqual(warnings, [])
        self.assertEqual(loaded["report"], pr.DEFAULT_RULES["report"])

    def test_missing_report_no_warning(self):
        path = self._write({"enabled": True,
                            "screen": {"heat_screen_e": 40},
                            "deep_verify": {"max_per_scan": 3, "deadline_s": 120},
                            "risk": {"weights": {"heat": 0.4, "growth": 0.15,
                                                 "breadth": 0.2, "rumor": 0.25},
                                     "breadth_full_sources": 10,
                                     "levels": {"suspect": 35, "high": 60,
                                                "urgent": 80},
                                     "floors": []},
                            "watch_queries": [], "rss_sources": []})
        loaded, warnings = pr.load_rules(str(path))
        self.assertEqual(loaded["report"], pr.DEFAULT_RULES["report"])
        self.assertEqual(warnings, [])

    def test_report_not_object(self):
        path = self._write({"report": [1, 2]})
        loaded, warnings = pr.load_rules(str(path))
        self.assertEqual(loaded["report"], pr.DEFAULT_RULES["report"])
        self.assertTrue(any("report" in w for w in warnings))

    def test_report_bad_values(self):
        path = self._write({"report": {"enabled": "yes", "max_llm_calls": 99,
                                       "max_entries": 0,
                                       "max_chars_per_entry": 10,
                                       "deadline_s": 5, "max_tokens": 100}})
        loaded, warnings = pr.load_rules(str(path))
        self.assertEqual(loaded["report"],
                         {"enabled": True,           # 坏类型退默认
                          "max_llm_calls": 5,        # 99 夹取到 5
                          "max_entries": 1,          # 0 夹取到 1
                          "max_chars_per_entry": 50,  # 10 夹取到 50
                          "deadline_s": 10,          # 5 夹取到 10
                          "max_tokens": 200,         # 100 夹取到 200
                          "max_parse_retries": 1})   # 未提供 → 默认 1
        self.assertTrue(any("report.enabled" in w for w in warnings))
        self.assertTrue(any("report.max_llm_calls" in w for w in warnings))

    def test_report_valid_values_pass_through(self):
        path = self._write({"report": {"enabled": False, "max_llm_calls": 3,
                                       "max_entries": 5, "max_chars_per_entry": 120,
                                       "deadline_s": 30, "max_tokens": 800,
                                       "max_parse_retries": 2}})
        loaded, warnings = pr.load_rules(str(path))
        self.assertEqual(loaded["report"],
                         {"enabled": False, "max_llm_calls": 3, "max_entries": 5,
                          "max_chars_per_entry": 120, "deadline_s": 30,
                          "max_tokens": 800, "max_parse_retries": 2})
        self.assertFalse(any("report" in w for w in warnings))

    def test_report_upper_bounds_clamped(self):
        """5000001 夹到 5000000、deadline 3601 夹到 3600；正好等于上限的值原样通过。"""
        path = self._write({"report": {"deadline_s": 3601, "max_tokens": 5000001}})
        loaded, warnings = pr.load_rules(str(path))
        self.assertEqual(loaded["report"]["max_tokens"], 5000000)
        self.assertEqual(loaded["report"]["deadline_s"], 3600)
        self.assertTrue(any("report.max_tokens=5000001" in w for w in warnings))
        self.assertTrue(any("report.deadline_s=3601" in w for w in warnings))
        path = self._write({"report": {"deadline_s": 3600, "max_tokens": 5000000}})
        loaded, warnings = pr.load_rules(str(path))
        self.assertEqual(loaded["report"]["max_tokens"], 5000000)
        self.assertEqual(loaded["report"]["deadline_s"], 3600)
        self.assertFalse(any("report" in w for w in warnings))

    def test_patrol_report_coerces_rules(self):
        report = PatrolReport(rules={"max_llm_calls": 99, "max_entries": 0,
                                     "max_chars_per_entry": 10, "enabled": "x",
                                     "deadline_s": 9999, "max_tokens": 5000001,
                                     "max_parse_retries": 99})
        self.assertEqual(report.rules["max_llm_calls"], 5)
        self.assertEqual(report.rules["max_entries"], 1)
        self.assertEqual(report.rules["max_chars_per_entry"], 50)
        self.assertEqual(report.rules["max_parse_retries"], 3)   # 99 夹取到 3
        self.assertTrue(report.rules["enabled"])   # 坏类型退默认 True
        self.assertEqual(report.rules["deadline_s"], 3600)
        self.assertEqual(report.rules["max_tokens"], 5000000)

    def test_patrol_report_default_budget_and_deadline(self):
        report = PatrolReport()
        self.assertEqual(report.rules["max_tokens"], 1000000)
        self.assertEqual(report.rules["deadline_s"], 3600)
        report = PatrolReport(rules={})
        self.assertEqual(report.rules, {
            "enabled": True, "max_llm_calls": 1, "max_entries": 20,
            "max_chars_per_entry": 300, "deadline_s": 3600, "max_tokens": 1000000,
            "max_parse_retries": 1})


class TestValidators(unittest.TestCase):
    """代码校验器纯函数（与 assistant/skills/research/pipeline.py 同口径）。"""

    def test_truth_verdict_words(self):
        for word in ("是真的", "是假的", "属实", "谣言为真", "基本属实", "不实"):
            self.assertTrue(_truth_verdict_unsafe(f"结论{word}"), word)

    def test_overclaim_words(self):
        for word in ("证明", "足以说明", "无疑是", "铁证", "实锤", "盖棺定论"):
            self.assertTrue(_overclaim_unsafe(f"这{word}没问题"), word)

    def test_url(self):
        self.assertTrue(_has_url("见 https://a.example"))
        self.assertTrue(_has_url("见 http://a.example"))
        self.assertFalse(_has_url("没有链接"))

    def test_clean_text_passes(self):
        self.assertFalse(_truth_verdict_unsafe("热度环比上升"))
        self.assertFalse(_overclaim_unsafe("热度环比上升"))
        self.assertFalse(_has_url("热度环比上升"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
