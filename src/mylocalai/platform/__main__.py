# -*- coding: utf-8 -*-
"""平台命令行入口（platform/__main__.py）。

用法：
    python -m mylocalai.platform --once                 # 跑一次巡检（可挂 Windows 计划任务）
    python -m mylocalai.platform --once --query "话题A" --query "话题B"
    python -m mylocalai.platform --status               # 调度器状态 + 最近一次巡检摘要
    python -m mylocalai.platform --serve                # 前台调度循环（Ctrl-C 停）
    python -m mylocalai.platform --once --json          # 机器可读输出

退出码：0 = 巡检正常结束（completed/partial/cancelled/skipped 都是合法状态，
skipped 通常是未授权外部检索——按提示去设置里开授权）；1 = failed。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional

from mylocalai.platform.risk import LEVEL_LABELS
from mylocalai.util.console_io import force_utf8_stdio

#: 状态 → 中文口径（skipped 不是错误，是要去授权的提示）。
_STATUS_TEXT = {
    "completed": "完成", "partial": "部分完成（有降级）", "cancelled": "已取消",
    "skipped": "跳过（未授权外部检索/无监控词）", "failed": "失败",
}

#: 巡检报告叙述状态 → 中文口径（与 web/static/platform.js 的 LLM_STATUS_TEXT、
#: platform/store.py REPORT_LLM_STATUSES 同封闭集；新增报告的 narrative.reason_text
#: 优先，这里只是旧 payload / 缺 reason_text 时的兜底；越界值如实显示原值，不猜）。
_LLM_STATUS_TEXT = {
    "ok": "已生成", "disabled": "已关闭", "unavailable": "模型不可用",
    "budget_exhausted": "预算耗尽", "cancelled": "已取消",
    "skipped_empty": "本轮无新发现", "error": "生成异常",
}

#: 事件阶段 → 中文（事件聚类 events[].event_stage；越界原样显示）。
_EVENT_STAGE_TEXT = {"pre": "事前", "post": "事后", "other": "其他"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m mylocalai.platform",
        description="热门信息监测平台：自动发现 → 初筛 → 深查 → 传播风险分级")
    parser.add_argument("--once", action="store_true",
                        help="立即跑一次巡检并打印结果（默认行为）")
    parser.add_argument("--query", action="append", default=None,
                        help="指定查询词（可重复）；缺省用库内启用中的监控词")
    parser.add_argument("--status", action="store_true",
                        help="只看调度器状态与最近一次巡检摘要，不跑巡检")
    parser.add_argument("--serve", action="store_true",
                        help="前台运行调度循环（按规则间隔自动巡检，Ctrl-C 停止）")
    parser.add_argument("--interval", type=int, default=None,
                        help="覆盖巡检间隔（秒，下限 10）；仅 --serve 有效")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    return parser


# ---------------------------------------------------------------------------
# 口径小工具（全部只读、只格式化，不改写后端事实）
# ---------------------------------------------------------------------------

def _obj(value: Any) -> Dict[str, Any]:
    """安全取 dict：非 dict → {}（坏形状不炸 CLI）。"""
    return value if isinstance(value, dict) else {}


def _src_tag(source: Any) -> str:
    """叙述条目的来源标识：code_fallback → 代码兜底，llm → 模型；旧数据无 source 不加标签。"""
    value = str(source or "").strip().lower()
    if value == "code_fallback":
        return "（代码兜底）"
    if value == "llm":
        return "（模型）"
    return ""


def _num_or_none(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _risk_text(level: Any) -> str:
    raw = str(level or "").strip()
    return LEVEL_LABELS.get(raw, raw or "未提供")


def _entry_line(entry: Dict[str, Any]) -> str:
    level = LEVEL_LABELS.get(str(entry.get("risk_level") or ""), "?")
    e = entry.get("e_score")
    e_text = f"E={e:.1f}" if isinstance(e, (int, float)) else "E=?"
    verdict = entry.get("verdict_label") or "未深查"
    score = entry.get("risk_score")
    verdict_text = f"{verdict}({score:g})" if isinstance(score, (int, float)) else verdict
    title = str(entry.get("title") or "")[:40]
    return (f"  [{level}] {title}  {e_text}  {verdict_text}"
            f"  {entry.get('url') or ''}")


def _report_deep(report: Dict[str, Any]) -> Dict[str, Any]:
    """深查口径：优先 counts.deep；缺省时退回 data_quality.coverage / deep_summary。"""
    counts = _obj(report.get("counts"))
    deep = _obj(counts.get("deep"))
    if deep:
        return deep
    dq = _obj(report.get("data_quality"))
    cov = _obj(dq.get("coverage"))
    if cov:
        return {
            "triggered": cov.get("deep_triggered"),
            "executed": cov.get("deep_executed"),
            "completed": cov.get("deep_completed"),
            "degraded": cov.get("deep_degraded"),
            "failed": cov.get("deep_failed"),
            "not_triggered": cov.get("not_triggered"),
            "candidates": cov.get("candidates"),
        }
    limits = _obj(_obj(report.get("sections")).get("risks_limitations"))
    ds = limits.get("deep_summary")
    if isinstance(ds, dict):
        inner = ds.get("deep") if isinstance(ds.get("deep"), dict) else ds
        return inner if isinstance(inner, dict) else {}
    return {}


def _deep_text(deep: Dict[str, Any], *, full: bool = False) -> str:
    """深查汇总一行：深查执行（完成/降级）· 有效核查；full 时补触发/未触发等明细。

    口径（诊断 §5）：verified/executed = 深查执行（含降级/超时）；completed = 完成；
    with_claim = 有效核查（completed 且有事实主张）；两者不可混为一谈。
    """
    if not isinstance(deep, dict) or not deep:
        return ""
    executed = _num_or_none(deep.get("executed"))
    completed = _num_or_none(deep.get("completed"))
    degraded = _num_or_none(deep.get("degraded"))
    with_claim = _num_or_none(deep.get("with_claim"))
    parts: List[str] = []
    if executed is not None:
        text = f"深查执行 {executed:g}"
        inner: List[str] = []
        if completed is not None:
            inner.append(f"完成 {completed:g}")
        if degraded is not None:
            inner.append(f"降级 {degraded:g}")
        if inner:
            text += "（" + " / ".join(inner) + "）"
        parts.append(text)
    else:
        if completed is not None:
            parts.append(f"深查完成 {completed:g}")
        if degraded is not None:
            parts.append(f"深查降级 {degraded:g}")
    if with_claim is not None:
        parts.append(f"有效核查 {with_claim:g}")
    if full:
        always = ("triggered", "not_triggered")
        extras = (("triggered", "触发"), ("attempted", "尝试"),
                  ("timeout_with_label", "超时带标签"), ("failed", "失败"),
                  ("not_triggered", "未触发"), ("no_claim", "无主张"),
                  ("valid_no_claim", "有效无主张"),
                  ("unreliable_no_claim", "不可靠无主张"),
                  ("risk_hits", "核查风险命中"))
        for key, label in extras:
            value = _num_or_none(deep.get(key))
            if value is None:
                continue
            if value or key in always:
                parts.append(f"{label} {value:g}")
    if not parts:
        # 某些实现可能给 deep_summary 一段现成文字
        for key in ("text", "summary", "message"):
            text = str(deep.get(key) or "").strip()
            if text:
                return text
    return " · ".join(parts)


def _summary_deep(summary: Dict[str, Any]) -> Dict[str, Any]:
    """从 summary 里拿深查口径：优先报告 counts.deep，其次 counters.deep。"""
    report = _obj(summary.get("report"))
    if report:
        deep = _report_deep(report)
        if deep:
            return deep
    counters = _obj(summary.get("counters"))
    return _obj(counters.get("deep"))


def _report_stats_bits(report: Dict[str, Any]) -> List[str]:
    """报告级新口径计数（仅新 payload 有；旧 payload 返回空 → 维持旧输出）。"""
    counts = _obj(report.get("counts"))
    bits: List[str] = []
    if any(k in counts for k in ("candidate_hits", "new_candidates", "existing_url_hits")):
        hits = counts.get("candidate_hits", counts.get("candidates", 0))
        new_n = counts.get("new_candidates", counts.get("candidates", 0))
        existing = counts.get("existing_url_hits", counts.get("deduped", 0))
        bits.append(f"候选命中 {hits} 条（新增 {new_n} 条、跨轮 URL 已见 {existing} 条）")
    deep_text = _deep_text(_report_deep(report))
    if deep_text:
        bits.append(deep_text)
    return bits


def _fact_line(fact: Dict[str, Any]) -> str:
    """事实行：只转述来源记录；摘要只取原文 snippet，缺失明确说明。

    risk_reasons / spread_risk_factors 是传播风险说明，单独一行展示，绝不冒充
    摘要或核查结论（旧 payload 的 facts.snippet 若曾被回退成 risk_reasons，那属于
    历史数据；新 payload 由 pipeline 从 entry.snippet 透传原文）。
    """
    entry = f"E{fact['entry_id']}" if fact.get("entry_id") is not None else "未落库条目"
    parts = [entry, str(fact.get("title") or "未提供")]
    source = str(fact.get("source_domain") or "未提供")
    tier = str(fact.get("source_tier") or "").strip()
    if tier:
        source += f"（{tier}）"
    parts.append(f"来源 {source}")
    time_bits: List[str] = []
    published = fact.get("published_at") or fact.get("discovered_at")
    if published:
        time_bits.append(f"发布 {published}")
    if fact.get("first_seen_at"):
        time_bits.append(f"首次收录 {fact['first_seen_at']}")
    if fact.get("recency_bucket"):
        time_bits.append(f"时效 {fact['recency_bucket']}")
    parts.append("时间 " + (" · ".join(time_bits) if time_bits else "未提供"))
    if fact.get("is_new_this_scan") is True:
        parts.append("本轮新增")
    elif fact.get("is_new_this_scan") is False:
        parts.append("存量命中")
    seen_count = fact.get("seen_count")
    if isinstance(seen_count, int) and seen_count:
        parts.append(f"累计命中 {seen_count} 次")
    deep_label = (fact.get("deep_check_label") or fact.get("verdict_label")
                  or fact.get("deep_status") or "未提供")
    parts.append(f"深查 {deep_label}")
    verdict_label = str(fact.get("verdict_label") or "").strip()
    if verdict_label and verdict_label != deep_label:
        parts.append(f"核查结论 {verdict_label}")
    for key, label, fmt in (("e_score", "E", "{:.1f}"),
                            ("risk_score", "核查风险分", "{:g}"),
                            ("spread_risk_score", "传播风险分", "{:g}")):
        num = _num_or_none(fact.get(key))
        if num is not None:
            parts.append(f"{label}={fmt.format(num)}")
    if fact.get("risk_level"):
        parts.append(f"风险档 {_risk_text(fact.get('risk_level'))}")
    lines = ["      " + " · ".join(parts)]
    snippet = str(fact.get("snippet") or "").strip()
    lines.append("      摘要：" + (snippet if snippet and snippet != "未提供" else "来源未提供摘要"))
    reasons = fact.get("risk_reasons")
    if isinstance(reasons, list) and reasons:
        reason_text = "；".join(str(r).strip() for r in reasons if str(r).strip())
        if reason_text:
            lines.append("      风险说明：" + reason_text)
    factors = fact.get("spread_risk_factors")
    if isinstance(factors, dict) and factors:
        lines.append("      传播风险因子：" + "；".join(f"{k}={v}" for k, v in factors.items()))
    elif isinstance(factors, list) and factors:
        factor_text = "；".join(str(r).strip() for r in factors if str(r).strip())
        if factor_text:
            lines.append("      传播风险因子：" + factor_text)
    return "\n".join(lines)


def _event_line(event: Dict[str, Any], indent: str = "      ") -> str:
    """事件卡（events[]，规则聚类）：标题/阶段/成员/来源/代表条/风险/摘要/依据。"""
    event = event if isinstance(event, dict) else {}
    event_id = str(event.get("event_id") or "未编号")
    title = str(event.get("title") or "未提供")
    stage_raw = str(event.get("event_stage") or "").strip()
    stage = _EVENT_STAGE_TEXT.get(stage_raw, stage_raw or "未提供")
    tr = event.get("time_range")
    if isinstance(tr, dict):
        time_text = f"{tr.get('start') or '未提供'} 至 {tr.get('end') or '未提供'}"
    elif tr:
        time_text = str(tr)
    else:
        time_text = "未提供"
    ids = [str(i) for i in (event.get("entry_ids") or [])]
    ids_text = "、".join(i if i.startswith("E") else f"E{i}" for i in ids) or "未提供"
    entry_count = event.get("entry_count")
    if entry_count is None:
        entry_count = len(ids)
    sources = event.get("sources") or []
    source_parts: List[str] = []
    for src in sources:
        if isinstance(src, dict):
            domain = str(src.get("domain") or src.get("name") or "").strip()
            tier = str(src.get("tier") or "").strip()
            if domain:
                source_parts.append(f"{domain}（{tier}）" if tier else domain)
        elif str(src).strip():
            source_parts.append(str(src).strip())
    source_count = event.get("source_count")
    if source_count is None:
        source_count = len(sources)
    rep = event.get("representative_entry_id")
    if rep is None:
        rep_text = "未提供"
    else:
        rep_text = str(rep) if str(rep).startswith("E") else f"E{rep}"
    e = _num_or_none(event.get("e_score"))
    e_text = f"E={e:.1f}" if e is not None else "E=?"
    parts = [f"【事件 {event_id}】{title}", f"阶段 {stage}", f"时间 {time_text}",
             f"成员 {ids_text}（{entry_count} 条）",
             f"来源 {source_count} 个" + (f"：{'、'.join(source_parts)}" if source_parts else ""),
             f"代表条目 {rep_text}", f"传播风险 {_risk_text(event.get('risk_level'))}", e_text]
    lines = [indent + " · ".join(parts)]
    snippet = str(event.get("snippet") or "").strip()
    if snippet and snippet != "未提供":
        lines.append(indent + "  事件摘要：" + snippet)
    reasons = event.get("reasons")
    reason_text = ""
    if isinstance(reasons, list):
        reason_text = "；".join(str(r).strip() for r in reasons if str(r).strip())
    elif isinstance(reasons, str):
        reason_text = reasons.strip()
    method = str(event.get("method") or "").strip()
    if method or reason_text:
        tail: List[str] = []
        if method:
            tail.append(f"方法 {method}")
        if reason_text:
            tail.append(f"聚类依据 {reason_text}")
        lines.append(indent + "  " + " · ".join(tail))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 报告打印
# ---------------------------------------------------------------------------

def _print_report(report: Dict[str, Any]) -> None:
    """巡检报告段（runner._build_report 挂进 summary 的 payload）。

    口径：计数/来源事实由代码汇总，永远有效；叙述总结是可选增强（LLM 组织，
    不做真假判断）。优先读 narrative（{status, reason_code, reason_text, impact}），
    旧 payload 只有 llm_status 时退回中文映射。叙述未生成时如实说明原因，不把
    "模型不可用"说成整张报告失败；叙事条目按 source 标"模型/代码兜底"。
    """
    if not isinstance(report, dict):
        return
    narrative = _obj(report.get("narrative"))
    llm_status = str(narrative.get("status") or report.get("llm_status") or "")
    narrative_ok = llm_status == "ok"
    reason = str(narrative.get("reason_text") or "").strip() \
        or _LLM_STATUS_TEXT.get(llm_status, llm_status or "状态未知")
    sections = report.get("sections")
    if not narrative_ok:
        print(f"巡检报告：本轮未生成叙述性报告（{reason}）；叙述总结未生成（{reason}），"
              f"计数与来源事实为代码汇总，仍有效。以下为代码汇总")
    else:
        print("巡检报告：")
    print(f"  {str(report.get('title') or '').strip() or '（无标题）'}")
    stats_bits = _report_stats_bits(report)
    if stats_bits:
        print("  计数：" + " · ".join(stats_bits))
    summary_text = str(report.get("summary") or "").strip()
    if summary_text and not isinstance(sections, dict):
        print(f"  {summary_text}")
    if isinstance(sections, dict):
        _print_report_sections(report, sections, llm_status)
        return
    if not narrative_ok:
        return                      # 旧 payload 非 ok：叙事区本就为空，不摆空标题
    for note in report.get("topic_notes") or []:
        if not isinstance(note, dict):
            continue
        query = str(note.get("query") or "").strip()
        text = str(note.get("note") or "").strip()
        if query or text:
            print(f"  · {query or '（未命名监控词）'}：{text}")
    for item in (report.get("analysis") or [])[:3]:
        if not isinstance(item, dict):
            continue
        point = str(item.get("point") or "").strip()
        ids = [str(i) for i in (item.get("entry_ids") or [])]
        suffix = f"（条目 {', '.join(ids)}）" if ids else ""
        if point or suffix:
            print(f"  · {point}{suffix}")
    risks = str(report.get("risks") or "").strip()
    if risks:
        print(f"  风险提示：{risks}")
    followups = [str(f).strip() for f in (report.get("followups") or [])
                 if str(f or "").strip()]
    if followups:
        print("  后续跟进：")
        for text in followups:
            print(f"   - {text}")


def _print_report_sections(report: Dict[str, Any],
                           sections: Dict[str, Any], llm_status: str) -> None:
    """Print the additive six-part report without flattening topic associations.

    计数/来源事实来自代码汇总；叙述性条目（观点/洞察/结论/建议）按 source 标
    "模型/代码兜底"，不再因 llm_status 非 ok 整体隐藏（新 payload 的 fallback
    由代码确定性生成）。旧 payload 无 source 的条目保持旧输出。
    """
    narrative_ok = llm_status == "ok"
    narrative = _obj(report.get("narrative"))
    reason = str(narrative.get("reason_text") or "").strip() \
        or _LLM_STATUS_TEXT.get(llm_status, llm_status or "状态未知")
    counts = _obj(report.get("counts"))
    deep = _report_deep(report)
    basic = _obj(sections.get("basic_info"))
    executive = _obj(sections.get("executive_summary"))
    scope = _obj(sections.get("scope_methodology"))
    core = _obj(sections.get("core_information"))
    insights = _obj(sections.get("insights"))
    limits = _obj(sections.get("risks_limitations"))

    print("  1. 标题与基本信息")
    print(f"    轮次：{basic.get('scan_id', '未提供')} · 时间：{basic.get('as_of') or '未提供'}"
          f" · 状态：{basic.get('scan_status') or '未提供'}")
    print(f"    话题：{'、'.join(basic.get('topics') or []) or '未提供'}")

    print("  2. 执行摘要：核心结论、关键发现与主要建议")
    summary = str(executive.get("summary") or "").strip()
    fallback_summary = str(executive.get("fallback_summary") or "").strip()
    if not narrative_ok:
        summary = fallback_summary or summary or str(report.get("summary") or "").strip()
    if summary:
        label = "核心结论（总体）" if narrative_ok else "代码兜底摘要（总体）"
        print(f"    {label}：{summary}")
    for label, key in (("核心结论", "core_conclusions"), ("关键发现", "key_findings")):
        rows = executive.get(key) or []
        for row in rows:
            if not isinstance(row, dict):
                continue
            text = str(row.get("text") or "").strip()
            if not text:
                continue
            ids = ", ".join(str(i) for i in row.get("entry_ids", []))
            suffix = f"（条目 {ids}）" if ids else ""
            tag = _src_tag(row.get("source")) or ("" if narrative_ok else "（代码兜底）")
            print(f"    [{row.get('query') or '未命名话题'}] {label}{tag}：{text}{suffix}")
    for rec in (executive.get("main_recommendations") or []):
        if isinstance(rec, dict):
            text = str(rec.get("text") or "").strip()
            tag = _src_tag(rec.get("source")) or ("" if narrative_ok else "（代码兜底）")
        else:
            text = str(rec or "").strip()
            tag = "" if narrative_ok else "（代码兜底）"
        if text:
            print(f"    主要建议{tag}：{text}")

    print("  3. 数据来源与范围口径")
    sources = [str(s) for s in (scope.get("sources") or []) if str(s).strip()]
    print(f"    来源域名：{'、'.join(sources) or '未提供'}")
    source_details = scope.get("source_details")
    if isinstance(source_details, list) and source_details:
        tier_parts: List[str] = []
        for item in source_details:
            if not isinstance(item, dict):
                continue
            domain = str(item.get("domain") or "").strip()
            if not domain:
                continue
            tier = str(item.get("tier") or "未分层").strip()
            count = item.get("entry_count", 0)
            tier_parts.append(f"{domain}（{tier}，{count} 条）")
        if tier_parts:
            print(f"    来源分层：{'、'.join(tier_parts)}")
        tier_counts = scope.get("source_tier_counts")
        if isinstance(tier_counts, dict) and tier_counts:
            print("    来源档位分布：" + "、".join(f"{k} {v} 条" for k, v in tier_counts.items()))
    time_range = _obj(scope.get("time_range"))
    publication_span = _obj(scope.get("publication_span"))
    discovery_span = _obj(scope.get("discovery_span"))
    if publication_span:
        cov = ""
        if publication_span.get("total") is not None:
            cov = (f"（覆盖 {publication_span.get('covered', 0)}/"
                   f"{publication_span.get('total', 0)}，按 "
                   f"{publication_span.get('basis') or 'published_at'}）")
        if publication_span.get("available") or publication_span.get("start") not in (None, "", "未提供"):
            print(f"    发布跨度：{publication_span.get('start') or '未提供'} 至 "
                  f"{publication_span.get('end') or '未提供'}{cov}")
        else:
            print(f"    发布跨度：未提供{cov}")
    else:
        print(f"    时间范围：{time_range.get('start') or '未提供'} 至 {time_range.get('end') or '未提供'}")
    if discovery_span:
        print(f"    本轮首次收录：{discovery_span.get('start') or '未提供'} 至 "
              f"{discovery_span.get('end') or '未提供'}（新增 "
              f"{discovery_span.get('new_this_scan', 0)} 条，按 "
              f"{discovery_span.get('basis') or 'first_seen_at'}）")
    freshness = _obj(scope.get("freshness"))
    if freshness:
        print(f"    时效分布：7 天内 {freshness.get('within_7d', 0)} · 30 天内 {freshness.get('within_30d', 0)}"
              f" · 超过 30 天 {freshness.get('older_30d', 0)} · 未知 {freshness.get('unknown', 0)}")
    print(f"    业务范围：{'、'.join(scope.get('business_scope') or []) or '未提供'}")
    sample = _obj(scope.get("sample_scope"))
    if any(k in sample for k in ("candidate_hits", "new_candidates", "existing_url_hits")):
        print(f"    样本：命中 {sample.get('candidate_hits', '未统计')} 条"
              f"（新增 {sample.get('new_candidates', '未统计')} 条、跨轮 URL 已见 "
              f"{sample.get('existing_url_hits', '未统计')} 条）"
              f" · 深查执行 {sample.get('verified', '未统计')}"
              f" · 去重 {sample.get('deduped', '未统计')} · 降级 {sample.get('degraded', '未统计')}")
    else:
        print(f"    样本：候选 {sample.get('candidate_rows', '未统计')} · 深查 {sample.get('verified', '未统计')}"
              f" · 去重 {sample.get('deduped', '未统计')} · 降级 {sample.get('degraded', '未统计')}")
    if counts:
        count_bits: List[str] = []
        if any(k in counts for k in ("candidate_hits", "new_candidates", "existing_url_hits")):
            count_bits.append(
                f"候选命中 {counts.get('candidate_hits', '未统计')} 条"
                f"（新增 {counts.get('new_candidates', '未统计')} 条、跨轮 URL 已见 "
                f"{counts.get('existing_url_hits', '未统计')} 条）")
        if "batch_url_deduped" in counts or "fingerprint_deduped" in counts:
            count_bits.append(f"批内 URL 去重 {counts.get('batch_url_deduped', 0)} 条"
                              f" · 标题指纹去重 {counts.get('fingerprint_deduped', 0)} 条")
        if count_bits:
            print("    候选漏斗：" + " · ".join(count_bits))
    for key, value in (scope.get("indicator_definitions") or {}).items():
        print(f"    指标 {key}：{value}")
    print(f"    统计口径：{scope.get('statistics_scope') or '未提供'}")

    print("  4. 核心信息总结：来源记录与观点分开")
    opinions_printed = 0
    events_printed = 0
    for topic in core.get("topics") or []:
        if not isinstance(topic, dict):
            continue
        query = topic.get("query") or "未命名话题"
        print(f"    【{query}】来源记录（非独立核验）：")
        for fact in topic.get("facts") or []:
            if isinstance(fact, dict):
                print(_fact_line(fact))
        if "events" in topic and isinstance(topic.get("events"), list):
            for event in topic.get("events") or []:
                print(_event_line(event))
                events_printed += 1
        else:
            # 旧 payload 兼容：没有 events 字段时才打印旧 key_events；新 payload
            # 的 key_events 置空（事件看 events 卡），不再重复罗列条目。
            for event in topic.get("key_events") or []:
                if not isinstance(event, dict):
                    continue
                entry = f"E{event['entry_id']}" if event.get("entry_id") is not None else "未落库条目"
                print(f"      重点事件/条目（按风险与 E 排序，非事件聚类）：{entry} · "
                      f"{event.get('title') or '未提供'} · 来源 {event.get('source_domain') or '未提供'} · "
                      f"风险 {event.get('risk_level') or '未提供'} · E={event.get('e_score') or '未提供'} · "
                      f"{event.get('snippet') or '未提供'} · 深查 {event.get('deep_check_label') or '未提供'}")
        for opinion in topic.get("opinions") or []:
            if isinstance(opinion, dict):
                text = str(opinion.get("text") or "").strip()
                ids = ", ".join(str(i) for i in opinion.get("entry_ids", []))
                tag = _src_tag(opinion.get("source"))
            else:
                text = str(opinion or "").strip()
                ids = ""
                tag = ""
            if not text:
                continue
            suffix = f"（条目 {ids}）" if ids else ""
            print(f"      观点{tag}：{text}{suffix}")
            opinions_printed += 1
    if not events_printed:
        # 少数实现把 events 放在 core_information 或 payload 顶层：兼容读取一次。
        global_events = core.get("events") if isinstance(core.get("events"), list) else report.get("events")
        if isinstance(global_events, list):
            for event in global_events:
                print(_event_line(event))
                events_printed += 1
    if not narrative_ok and opinions_printed == 0:
        print(f"    本轮未生成叙述性观点（{reason}）。")

    print("  5. 分析洞察")
    insight_printed = 0
    for topic in insights.get("topics") or []:
        if not isinstance(topic, dict):
            continue
        has_rows = any(topic.get(key) for key in
                       ("trends", "comparisons", "causes", "impacts", "problems", "opportunities"))
        if narrative_ok or has_rows:
            print(f"    【{topic.get('query') or '未命名话题'}】")
        for label, key in (("趋势", "trends"), ("对比", "comparisons"), ("原因", "causes"),
                           ("影响", "impacts"), ("问题", "problems"), ("机会", "opportunities")):
            for item in topic.get(key) or []:
                if isinstance(item, dict):
                    text = str(item.get("text") or "").strip()
                    ids = item.get("entry_ids", []) or []
                    tag = _src_tag(item.get("source"))
                else:
                    text = str(item or "").strip()
                    ids = []
                    tag = ""
                if not text:
                    continue
                suffix = f"（条目 {', '.join(str(i) for i in ids)}）" if ids else ""
                print(f"      {label}{tag}：{text}{suffix}")
                insight_printed += 1
    if not narrative_ok and insight_printed == 0:
        print("    叙述性洞察未生成；未提供的分析不作推断。")

    print("  6. 风险与局限")
    print(f"    风险分布：{limits.get('risk_distribution') or '未统计'}")
    deep_text = _deep_text(deep, full=True)
    limits_deep = limits.get("deep_summary")
    if not deep_text and isinstance(limits_deep, dict):
        pooled = limits_deep.get("deep") if isinstance(limits_deep.get("deep"), dict) else limits_deep
        deep_text = _deep_text(pooled, full=True)
    if not deep_text and isinstance(limits_deep, str):
        deep_text = limits_deep.strip()
    if deep_text:
        print(f"    深查汇总：{deep_text}")
    # 顶层 notices 与 risks_limitations.notices 可能各给一份（新契约两处都有）：
    # 合并去重后逐条打印，避免只取其中一份漏掉告警。
    notices: List[Any] = []
    notice_seen = set()
    for bucket in (report.get("notices"), limits.get("notices")):
        if not isinstance(bucket, list):
            continue
        for notice in bucket:
            if isinstance(notice, dict):
                key = (str(notice.get("code") or ""), str(notice.get("message") or ""),
                       str(notice.get("count") or ""))
            else:
                key = ("", str(notice), "")
            if key in notice_seen:
                continue
            notice_seen.add(key)
            notices.append(notice)
    if notices:
        print("    提示/告警：")
        for notice in notices:
            if isinstance(notice, dict):
                message = str(notice.get("message") or "").strip()
                if not message:
                    code = str(notice.get("code") or "").strip()
                    count = notice.get("count")
                    message = f"{code}（{count}）" if code and count is not None else code
                if message:
                    print(f"    - {message}")
            elif str(notice).strip():
                print(f"    - {str(notice).strip()}")
    for label, key in (("数据缺口", "data_gaps"), ("口径限制", "scope_limitations"),
                       ("后续跟踪", "followups")):
        for item in limits.get(key) or []:
            print(f"    {label}：{item}")
    print(f"    样本偏差：{limits.get('sample_bias') or '未提供'}")
    print(f"    不确定性：{limits.get('uncertainty') or '未提供'}")


def _print_summary(summary: Dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    status = str(summary.get("status") or "failed")
    counters = summary.get("counters") or {}
    print(f"巡检结果：{_STATUS_TEXT.get(status, status)}（{status}）")
    bits = [f"查询词 {counters.get('queries', 0)} 个"]
    if any(k in counters for k in ("candidate_hits", "new_candidates", "existing_url_hits")):
        hits = counters.get("candidate_hits", counters.get("candidates", 0))
        new_n = counters.get("new_candidates", counters.get("candidates", 0))
        existing = counters.get("existing_url_hits", counters.get("deduped", 0))
        bits.append(f"候选命中 {hits} 条（新增 {new_n} 条、跨轮 URL 已见 {existing} 条）")
    else:
        bits.append(f"候选 {counters.get('candidates', 0)} 条")
    deep_text = _deep_text(_summary_deep(summary))
    if deep_text:
        bits.append(deep_text)
    else:
        bits.append(f"深查 {counters.get('verified', 0)} 条")
    bits.append(f"去重 {counters.get('deduped', 0)} 条")
    bits.append(f"降级 {counters.get('degraded', 0)} 次")
    print(" · ".join(bits))
    if summary.get("scan_id"):
        print(f"scan_id: {summary['scan_id']}")
    if summary.get("report") is not None:
        _print_report(summary["report"])       # 无 report 键（早退路径）时跳过
    for entry in summary.get("entries") or []:
        print(_entry_line(entry))
    for warning in summary.get("warnings") or []:
        print(f"注意：{warning}")
    if summary.get("error"):
        print(f"原因：{summary['error']}")
    if status == "skipped":
        print("提示：外部检索默认关闭。在网页「设置 → 隐私与授权」启用"
              "「public-search」提供方授权后重试。")


def _print_status(status: Dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return
    print(f"调度器：{'运行中' if status.get('running') else '未运行'}"
          f" · 开关 {'开' if status.get('enabled') else '关'}"
          f" · 间隔 {status.get('interval_s')}s"
          f" · 扫描中 {'是' if status.get('scan_in_progress') else '否'}")
    last = status.get("last_scan") or {}
    if last:
        counters = last.get("counters") or {}
        if any(k in counters for k in ("candidate_hits", "new_candidates", "existing_url_hits")):
            hits = counters.get("candidate_hits", counters.get("candidates", 0))
            new_n = counters.get("new_candidates", counters.get("candidates", 0))
            existing = counters.get("existing_url_hits", counters.get("deduped", 0))
            stats = (f" 候选命中 {hits}（新增 {new_n}、跨轮已见 {existing}）"
                     f" · 深查执行 {counters.get('verified', 0)}")
        else:
            stats = (f" 候选 {counters.get('candidates', 0)}"
                     f" · 深查 {counters.get('verified', 0)}")
        print(f"最近巡检：{last.get('status')}（scan_id={last.get('scan_id')}）{stats}")
        if last.get("error"):
            print(f"原因：{last['error']}")
    else:
        print("最近巡检：无记录")
    for warning in status.get("rule_warnings") or []:
        print(f"规则告警：{warning}")


def main(argv: Optional[List[str]] = None, *, runner: Any = None,
         scheduler: Any = None) -> int:
    """CLI 主流程。runner/scheduler 可注入（测试换 stub）。返回退出码。"""
    force_utf8_stdio()
    args = build_parser().parse_args(argv)

    if args.status:
        if scheduler is None:
            from mylocalai.platform.scheduler import PlatformScheduler
            scheduler = PlatformScheduler(runner=runner)
        _print_status(scheduler.status(), args.json)
        return 0

    if args.serve:
        if scheduler is None:
            from mylocalai.platform.scheduler import PlatformScheduler
            scheduler = PlatformScheduler(runner=runner)
        if args.interval is not None:
            # --interval 只影响本次进程：包一层规则加载器覆盖间隔
            from mylocalai.platform import rules as rules_mod
            base_loader = scheduler._rules_loader

            def _loader():
                loaded, warnings = base_loader()
                loaded["scan_interval_s"] = args.interval
                return loaded, warnings
            scheduler._rules_loader = _loader
        if not scheduler.start():
            print("调度器未启动：platform_rules.json 的 enabled=false。"
                  "设为 true 或用 --once 跑单次。")
            return 0
        print("调度循环已启动（Ctrl-C 停止）……")
        try:
            while scheduler.status().get("running"):
                import time
                time.sleep(0.5)
        except KeyboardInterrupt:
            print("\n收到中断，正在停止……")
        finally:
            scheduler.stop()
        return 0

    # 默认/--once：同步跑一次
    if runner is None:
        from mylocalai.platform.runner import PlatformRunner
        runner = PlatformRunner()
    summary = runner.scan(queries=args.query)
    _print_summary(summary, args.json)
    return 1 if summary.get("status") == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
