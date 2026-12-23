# -*- coding: utf-8 -*-
"""巡检报告技能核心（platform/report/pipeline.py）：一轮巡检 → 结构化报告 payload。

三段式（契约冻结）：
  1. `_aggregate()`：纯代码汇总，零 LLM——counts / topic_stats / highlights /
     changes / comparison / data_quality / notices 全部由代码计算
     （项目铁律：大模型不参与打分/分类/选站/计数）；
  2. `_narrate()`：LLM 一次调用（预算 rules["max_llm_calls"]，默认 1），解析失败
     时在同一 deadline 内最多重试 rules["max_parse_retries"] 次；只做语言组织与
     逻辑判断；system = SKILL.md 原文 + 机器契约；
  3. 代码校验器（纯函数，与 assistant/skills/research/pipeline.py 同口径**内嵌**
     实现——平台包不 import assistant）：安全闸（真假判定词/过度断言词/URL）+
     截断 + 白名单（query 集合 / entry_id 集合），不通过即丢弃并记 error。

降级文化（每个出口都有降级，build 永不抛）：
  - 前置门：report.enabled 假 → disabled；entries 空 → skipped_empty；
    取消 → cancelled（都不调 LLM）；
  - LLM 失败：err 含 budget → budget_exhausted；模型有响应但正文无法解析（输出
    截断/仅思考/解析失败）→ error + errors.category=llm_bad_output，gaps 写
    “本轮未生成叙述性报告：模型输出无法解析”；模型服务/API/连接/鉴权/未配置类
    错误、返回非 dict、缺全部关键键 → unavailable；调用抛异常 → error；一律记
    error + narrative.reason_code + legacy gaps 原因；
  - 解析类失败（输出无法解析/被截断/仅思考）在同一 deadline 内重试
    max_parse_retries 次；重试后仍失败按上面出口如实记 llm_status；
  - LLM 非 ok 时由确定性代码生成 topic_reports（opinions/conclusion/
    key_findings/insights/followups），标注 source="code_fallback"；summary 用
    `_fallback_summary`，counts 等代码汇总不受影响；
  - 事件聚类模块 import/调用失败 → events=[] 并记 error，facts 照常输出。

llm_status 封闭集与 platform/store.py 的 REPORT_LLM_STATUSES 逐字一致
（store.save_report 按同一集合校验，越界即 ValueError——两处漂移即写库失败）。

依赖方向：只 import 标准库；对 llm_client / events / heat / sources 全部惰性
import + 失败兜底，绝不因可选模块缺失让报告构建崩。
"""

from __future__ import annotations

import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

__all__ = ["PatrolReport", "REPORT_LLM_STATUSES", "DEFAULT_REPORT_RULES"]

#: payload schema 版本（additive；缺省按 1 旧版）
REPORT_SCHEMA = 2

#: llm_status 封闭集（契约冻结；与 platform/store.py REPORT_LLM_STATUSES 同值）
REPORT_LLM_STATUSES = ("ok", "disabled", "unavailable", "budget_exhausted",
                       "cancelled", "skipped_empty", "error")

#: report 段内置默认（与 platform/rules.py DEFAULT_RULES["report"] 逐字同值；
#: 文件整体缺失/段被摘掉时用它，改口径改 rules.py 与 platform_rules.json）
DEFAULT_REPORT_RULES: Dict[str, Any] = {
    "enabled": True,
    "max_llm_calls": 1,
    "max_entries": 20,
    "max_chars_per_entry": 300,
    # high 推理档会先消耗输出预算再写正文：默认值按"推理 + 完整 JSON 正文"给足，
    # 避免正文还没开始就被 max_tokens 截断（最高 5000000，最低 200，见 _coerce_report_rules）。
    # deadline 默认 3600 秒（1 小时）：报告可能包含多话题洞察与重试/备用链。
    "deadline_s": 3600,
    "max_tokens": 1000000,
    "max_parse_retries": 1,
}

#: 风险档位（升序；聚合排序口径 urgent>high>suspect>notice）
_RISK_LEVELS = ("notice", "suspect", "high", "urgent")

#: 环比状态封闭集（与 platform/heat.py growth_state 同口径）
_GROWTH_STATES = ("no_baseline", "flat", "up", "down", "unknown")
_GROWTH_STATE_LABELS = {"no_baseline": "暂无基准", "flat": "持平", "up": "上升",
                        "down": "下降", "unknown": "未知"}

#: 核查结论标签（与 rumor.verdict 同口径）
_LABEL_NO_CLAIM = "无可核实陈述"
_CLAIM_LABELS = ("高风险谣言", "疑似谣言", "存疑待核实", "低风险")
_RISK_HIT_LABELS = ("高风险谣言", "疑似谣言", "存疑待核实")

#: counts.deep 的全部键（从 entries 确定性计算）
_DEEP_KEYS = ("triggered", "attempted", "executed", "completed", "degraded",
              "timeout_with_label", "failed", "not_triggered", "no_claim",
              "valid_no_claim", "unreliable_no_claim", "with_claim", "risk_hits")

#: 降级事件阶段键（data_quality.by_stage / counts.degraded_by_stage）
_STAGE_KEYS = ("provider", "deep_degraded", "deep_failed", "dossier", "query", "scan")

#: LLM 输出的关键键（缺全部 → unavailable；缺个别由代码兜底）
_LLM_KEYS = ("title", "summary", "topic_notes", "analysis", "risks", "followups",
             "topic_reports")

#: 真假判定词（安全闸；与 assistant/skills/research/pipeline.py 的 _VERDICT_WORDS 同口径）
_TRUTH_VERDICT_WORDS = ("是真的", "是假的", "属实", "谣言为真", "基本属实", "不实")
#: 过度断言词（安全闸；"下断论"语气一律挡在报告之外）
_OVERCLAIM_WORDS = ("证明", "足以说明", "无疑是", "铁证", "实锤", "盖棺定论")
_TRUTH_VERDICT_RE = re.compile("|".join(re.escape(w) for w in _TRUTH_VERDICT_WORDS))
_OVERCLAIM_RE = re.compile("|".join(re.escape(w) for w in _OVERCLAIM_WORDS))
_URL_RE = re.compile(r"https?://[^\s<>\"'，。；、）】]+", re.I)

#: LLM 自由文本截断上限（字符；超长即截，不为塞内容而破上限）
_CAPS = {"title": 80, "summary": 600, "note": 300, "point": 400,
         "risks": 600, "followup": 120}

#: 代码侧条目标题的截断（标题来自外部检索结果，同样要有界）
_TITLE_CHARS = 80
#: top_titles：风险档最高、E 最高的前几条、每条多少字
_TOP_TITLES = 3
_TOP_TITLE_CHARS = 40
#: highlights 条数上限
_HIGHLIGHTS = 5
#: followups 条数上限
_FOLLOWUPS = 5
#: fallback key_findings / followups 条数上限
_FALLBACK_FINDINGS = 3
_FALLBACK_FOLLOWUPS = 3
#: recency / freshness 阈值（天）
_RECENCY_FRESH_DAYS = 3
_RECENCY_RECENT_DAYS = 7
_FRESH_7D = 7
_FRESH_30D = 30
#: 解析失败重试时追加到 user 的提示
_RETRY_HINT = "上次输出无法解析/被截断；请只输出合法 JSON，压缩篇幅确保闭合"

_SKILL_PATH = Path(__file__).resolve().parent / "SKILL.md"
_SKILL_FALLBACK = ("你是监测平台的巡检报告技能：只依据传入的清单做语言组织与逻辑判断，"
                   "不判真假、不自造数值与链接，没有就如实写缺口。")

#: 机器契约（pipeline 拼在 SKILL.md 之后进 system；JSON 键名锁定）
_MACHINE_CONTRACT = (
    '只输出 JSON：{"title":..,"summary":..,"topic_notes":[{"query","note"}],'
    '"analysis":[{"point","entry_ids"}],"risks":..,"followups":[..],'
    '"topic_reports":[{"query","conclusion","key_findings","opinions",'
    '"trends","comparisons","causes","impacts","problems","opportunities",'
    '"entry_ids"}]}；'
    "按输入话题分别写 topic_reports，不得跨话题合并；事实由代码从条目生成，模型只写观点/分析；"
    "topic_reports 的 key_findings、opinions 与六类洞察 trends、comparisons、causes、"
    "impacts、problems、opportunities 的数组元素一律是 "
    "{\"text\":\"...\",\"entry_ids\":[...]}（entry_ids 写本话题条目 id，如 \"E79\" 或 79）；"
    "只要有传入条目，就必须在六类洞察中写出有依据的观察（包括样本有限、来源单一、"
    "未深查等局限性问题）；能对应到哪几类就写哪几类，不得六类全留空，确无依据的类别才留空；"
    "不要编造；"
    "entry_ids 只能来自对应话题传入条目，query 只能来自本轮监控词清单；"
    "不得出现真假判定词与 URL；followups ≤5。"
)

_NARRATIVE_IMPACT = "仅影响 LLM 叙述字段；计数、条目与来源事实仍为代码汇总"


# ---------------------------------------------------------------------------
# 模块级纯助手（规整 / 排序 / 兜底；全部永不抛）
# ---------------------------------------------------------------------------

def _default_clock() -> str:
    """缺省时钟：本地时间 ISO 秒级（带偏移；与 store._now 同时格式）。"""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _as_int(value: Any, default: Optional[int] = None) -> Optional[int]:
    """宽松整数化：int 原样；整值浮点/整数字符串转 int；其他 → default。"""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else default
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _as_float(value: Any) -> Optional[float]:
    """有限实数或 None；布尔/NaN/inf/不可解析 → None（无热度不猜）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        out = float(value)
    elif isinstance(value, str):
        try:
            out = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    if out != out or out in (float("inf"), float("-inf")):
        return None
    return out


def _e_or_zero(value: Any) -> float:
    """E 分或 0.0（排序键用：None 当 0）。"""
    num = _as_float(value)
    return 0.0 if num is None else num


def _qkey(value: Any) -> str:
    """query_id 分组键（统一成字符串，容忍 int/str 混用）。"""
    return str(value if value is not None else "")


def _query_label(query: Any) -> str:
    """监控词展示名；缺 query 文本时用占位（不静默丢弃整行统计）。"""
    text = str(query.get("query") or "").strip() if isinstance(query, dict) else ""
    return text or "（未命名监控词）"


def _risk_labels() -> Dict[str, str]:
    """档位中文名（与 platform/risk.py LEVEL_LABELS 同口径；import 失败用内嵌副本）。"""
    try:
        from mylocalai.platform.risk import LEVEL_LABELS
        return dict(LEVEL_LABELS)
    except Exception:  # noqa: BLE001  risk 模块不可用时保底（值逐字一致）
        return {"notice": "关注", "suspect": "疑似", "high": "高危", "urgent": "紧急"}


def _risk_level_or_notice(level: Any) -> str:
    """档位规整：合法档位原样；缺失/越界 → notice（聚合侧保守取最低档）。"""
    text = str(level or "").strip()
    return text if text in _RISK_LEVELS else "notice"


def _growth_percent(e: Optional[float], e_prev: Optional[float]) -> float:
    """环比增幅（百分比）：(e-e_prev)/e_prev*100；e 或 e_prev 为 None/0 → 0.0（旧助手保留兼容）。"""
    if e is None or e_prev is None or e_prev == 0:
        return 0.0
    return round((e - e_prev) / e_prev * 100.0, 2)


def _growth_state(new: Any, old: Any) -> str:
    """环比状态（优先用 platform/heat.growth_state；import 失败用同口径内嵌副本）。"""
    try:
        from mylocalai.platform.heat import growth_state as _gs
        return _gs(new, old)
    except Exception:  # noqa: BLE001
        old_v = _as_float(old)
        if old_v is None or old_v == 0:
            return "no_baseline"
        new_v = _as_float(new)
        if new_v is None:
            return "unknown"
        if new_v > old_v:
            return "up"
        if new_v < old_v:
            return "down"
        return "flat"


def _tier_rank(tier: Any) -> int:
    """档位排序位次（与 retrieval.sources.tier_rank 同口径；import 失败用声明的默认顺序）。"""
    text = str(tier or "").strip()
    try:
        from mylocalai.retrieval.sources import tier_rank as _tr
        return int(_tr(text))
    except Exception:  # noqa: BLE001
        return {"官方权威": 0, "权威媒体/辟谣平台": 1, "一般门户媒体": 2,
                "自媒体/UGC": 3}.get(text, 4)


def _entry_tier(entry: Dict[str, Any]) -> str:
    """条目来源档位：entry.source_tier / domain_tier → classify_domain → 未知来源。"""
    tier = str(entry.get("source_tier") or entry.get("domain_tier") or "").strip()
    if tier:
        return tier
    domain = str(entry.get("domain") or "").strip()
    if not domain:
        return "未提供"
    try:
        from mylocalai.retrieval.sources import classify_domain
        tier = str(classify_domain(domain) or "").strip()
    except Exception:  # noqa: BLE001
        tier = ""
    return tier or "未知来源"


def _entry_deep_status(entry: Dict[str, Any]) -> str:
    """条目深查状态：优先 entry.deep_status；旧数据按 status 推导。"""
    raw = str(entry.get("deep_status") or "").strip()
    if raw:
        return raw
    status = str(entry.get("status") or "").strip()
    if status == "verified":
        return "completed"
    if status == "verify_failed":
        return "failed"
    return "not_triggered"


def _deep_counts(entries: List[Dict[str, Any]]) -> Dict[str, int]:
    """从条目的 status/verdict_label/deep_status 确定性统计深查漏斗。"""
    out: Dict[str, int] = {key: 0 for key in _DEEP_KEYS}
    for entry in entries:
        ds = _entry_deep_status(entry)
        status = str(entry.get("status") or "").strip()
        label = str(entry.get("verdict_label") or "").strip()
        executed = status == "verified"
        failed = status == "verify_failed"
        if ds == "not_triggered":
            out["not_triggered"] += 1
        else:
            out["triggered"] += 1
        if executed:
            out["executed"] += 1
        if failed:
            out["failed"] += 1
        if ds == "completed":
            out["completed"] += 1
        elif ds == "degraded":
            out["degraded"] += 1
        elif ds == "deadline_exhausted" and executed:
            out["timeout_with_label"] += 1
        if label == _LABEL_NO_CLAIM:
            out["no_claim"] += 1
            if ds == "completed":
                out["valid_no_claim"] += 1
            else:
                out["unreliable_no_claim"] += 1
        elif label in _CLAIM_LABELS and ds == "completed":
            out["with_claim"] += 1
            if label in _RISK_HIT_LABELS:
                out["risk_hits"] += 1
    out["attempted"] = out["executed"] + out["failed"]
    return out


def _deep_text(deep: Dict[str, Any]) -> str:
    """深查漏斗的成品中文短句（deep_summary.text）。"""
    return (f"深查触发 {deep.get('triggered', 0)} 条、执行 {deep.get('executed', 0)} 条"
            f"（完成 {deep.get('completed', 0)}、降级 {deep.get('degraded', 0)}、"
            f"超时带标签 {deep.get('timeout_with_label', 0)}）、失败 {deep.get('failed', 0)} 条；"
            f"有效核查 {deep.get('with_claim', 0)} 条；未触发 {deep.get('not_triggered', 0)} 条。")


def _cancelled(cancel_check: Optional[Callable[[], bool]]) -> bool:
    """取消探测：未传/探测失败 → 未取消（探测失败不误杀报告生成）。"""
    try:
        return bool(cancel_check()) if cancel_check is not None else False
    except Exception:  # noqa: BLE001
        return False


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    """整数夹取到 [lo, hi]；布尔/非整数 → 默认。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return min(max(value, lo), hi)


def _clamp_num(value: Any, default: Any, lo: float, hi: float) -> Any:
    """数值夹取到 [lo, hi]（保留 int/float 类型）；布尔/非数值 → 默认。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def _coerce_report_rules(raw: Any) -> Dict[str, Any]:
    """report 段规整（与 platform/rules.py _normalize_report 同口径夹取）。

    缺键退默认、坏类型退默认、越界夹取；**永不抛**（构造器不能炸调用方）。
    调用方传进来的 rules 通常是 load_rules() 规整过的 report 段，这里再夹一层
    只是保险：手传裸 dict 也烧不爆预算。
    """
    out: Dict[str, Any] = dict(DEFAULT_REPORT_RULES)
    if not isinstance(raw, dict):
        return out
    enabled = raw.get("enabled", out["enabled"])
    out["enabled"] = enabled if isinstance(enabled, bool) else DEFAULT_REPORT_RULES["enabled"]
    out["max_llm_calls"] = _clamp_int(raw.get("max_llm_calls"), out["max_llm_calls"], 1, 5)
    out["max_entries"] = _clamp_int(raw.get("max_entries"), out["max_entries"], 1, 50)
    out["max_chars_per_entry"] = _clamp_int(raw.get("max_chars_per_entry"),
                                            out["max_chars_per_entry"], 50, 2000)
    out["deadline_s"] = _clamp_num(raw.get("deadline_s"), out["deadline_s"], 10, 3600)
    out["max_tokens"] = _clamp_int(raw.get("max_tokens"), out["max_tokens"], 200, 5000000)
    out["max_parse_retries"] = _clamp_int(raw.get("max_parse_retries"),
                                          out["max_parse_retries"], 0, 3)
    return out


def _fallback_summary(counts: Dict[str, Any]) -> str:
    """代码兜底摘要（确定性概述：命中/新增/深查执行与降级/有效核查/风险档分布）。"""
    risk = counts.get("risk") or {}
    deep = counts.get("deep") if isinstance(counts.get("deep"), dict) else {}
    candidates = counts.get("new_candidates", counts.get("candidates", 0))
    hits = counts.get("candidate_hits", candidates)
    existing = counts.get("existing_url_hits", counts.get("deduped", 0))
    executed = deep.get("executed", counts.get("verified", 0))
    return (f"本轮巡检覆盖 {counts.get('queries', 0)} 个监控话题，"
            f"候选命中 {hits} 条（新增 {candidates} 条候选信息、跨轮 URL 已见 {existing} 条），"
            f"深查执行 {executed} 条（完成 {deep.get('completed', 0)} 条、降级 {deep.get('degraded', 0)} 条），"
            f"有效核查 {deep.get('with_claim', 0)} 条；"
            f"按传播风险分级，高危 {risk.get('high', 0)} 条、紧急 {risk.get('urgent', 0)} 条"
            f"（关注 {risk.get('notice', 0)} 条、疑似 {risk.get('suspect', 0)} 条）。")


def _rank_key(entry: Dict[str, Any]) -> Tuple[int, float]:
    """重点度排序键：风险档位降序 → E 降序（None 当 0）。

    sorted 稳定，同键条目保持传入顺序（runner 的 entries 顺序即发现顺序）。
    """
    return (-_RISK_LEVELS.index(_risk_level_or_notice(entry.get("risk_level"))),
            -_e_or_zero(entry.get("e_score")))


def _entry_snippet(entry: Dict[str, Any]) -> str:
    """条目原文摘要：只取 entry 自带 snippet；缺失返回 ""（不再回退 risk_reasons）。"""
    return str(entry.get("snippet") or "").strip()


def _published_raw(entry: Dict[str, Any]) -> str:
    """来源发布日期（legacy：缺 published_at 时回退 discovered_at）。"""
    return str(entry.get("published_at") or entry.get("discovered_at") or "").strip()


def _first_seen_raw(entry: Dict[str, Any]) -> str:
    """本轮首次收录时间（缺 first_seen_at 时回退 discovered_at，仅旧数据兼容）。"""
    return str(entry.get("first_seen_at") or entry.get("discovered_at") or "").strip()


def _parse_dt(text: Any) -> Optional[datetime]:
    """解析 ISO 时间（容忍 Z 与纯日期）；非法 → None。"""
    stamp = str(text or "").strip()
    if not stamp:
        return None
    normalized = stamp[:-1] + "+00:00" if stamp.endswith("Z") else stamp
    try:
        return datetime.fromisoformat(normalized)
    except (TypeError, ValueError, OverflowError):
        return None


def _date_part(text: Any) -> Optional[date]:
    """取日期（YYYY-MM-DD 前缀或 ISO 时间）；非法 → None。"""
    stamp = str(text or "").strip()
    if len(stamp) >= 10:
        try:
            return date.fromisoformat(stamp[:10])
        except ValueError:
            pass
    parsed = _parse_dt(stamp)
    return parsed.date() if parsed is not None else None


def _recency_bucket(published: Any, as_of: Any) -> str:
    """发布时效分桶：fresh(≤3天) / recent(≤7天) / stale(>7天) / unknown。"""
    pub = _date_part(published)
    ref = _date_part(as_of)
    if pub is None or ref is None:
        return "unknown"
    days = (ref - pub).days
    if days <= _RECENCY_FRESH_DAYS:
        return "fresh"
    if days <= _RECENCY_RECENT_DAYS:
        return "recent"
    return "stale"


# ---------------------------------------------------------------------------
# 输入规整（坏输入 → 合法空结果 + 如实记 error；全部永不抛）
# ---------------------------------------------------------------------------

def _coerce_scan_id(value: Any, errors: List[Dict[str, str]]) -> int:
    """scan_id 规整：整数（含整数字符串/整值浮点）原样；其他 → 0 + 记 error。"""
    if isinstance(value, bool):
        errors.append({"stage": "report", "category": "bad_scan_id",
                       "detail": f"scan_id 是布尔值（{value!r}），按 0 处理"})
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            pass
    errors.append({"stage": "report", "category": "bad_scan_id",
                   "detail": f"scan_id 不是整数（{value!r}），按 0 处理"})
    return 0


def _sanitize_entries(raw: Any, errors: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """entries 规整：非列表 → 空（记 error）；非对象元素跳过（记 error）。"""
    if not isinstance(raw, list):
        errors.append({"stage": "report", "category": "bad_entries",
                       "detail": f"entries 不是列表（{type(raw).__name__}），按空列表处理"})
        return []
    out: List[Dict[str, Any]] = []
    bad = 0
    for item in raw:
        if isinstance(item, dict):
            out.append(item)
        else:
            bad += 1
    if bad:
        errors.append({"stage": "report", "category": "bad_entry_item",
                       "detail": f"entries 有 {bad} 个非对象元素，已跳过"})
    return out


def _sanitize_queries(raw: Any, errors: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """queries 规整：None → 空；非列表/非对象元素 → 跳过（记 error）。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append({"stage": "report", "category": "bad_queries",
                       "detail": f"queries 不是列表（{type(raw).__name__}），按空列表处理"})
        return []
    out = [q for q in raw if isinstance(q, dict)]
    bad = len(raw) - len(out)
    if bad:
        errors.append({"stage": "report", "category": "bad_query_item",
                       "detail": f"queries 有 {bad} 个非对象元素，已跳过"})
    return out


def _sanitize_counters(raw: Any, errors: List[Dict[str, str]]) -> Dict[str, Any]:
    """counters 规整：None → {}；非对象 → {}（记 error，按零值处理）。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.append({"stage": "report", "category": "bad_counters",
                       "detail": f"counters 不是对象（{type(raw).__name__}），按零值处理"})
        return {}
    return raw


def _sanitize_prev_scan(raw: Any, errors: List[Dict[str, str]]) -> Optional[Dict[str, Any]]:
    """prev_scan 规整：None/dict 原样；其他类型 → None（记 error，不算环比）。"""
    if raw is None or isinstance(raw, dict):
        return raw
    errors.append({"stage": "report", "category": "bad_prev_scan",
                   "detail": f"prev_scan 不是对象（{type(raw).__name__}），不计算环比"})
    return None


def _sanitize_warnings(raw: Any, errors: List[Dict[str, str]]) -> List[str]:
    """warnings 规整：非列表 → 忽略（记 error）；元素统一成非空字符串。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append({"stage": "report", "category": "bad_warnings",
                       "detail": f"warnings 不是列表（{type(raw).__name__}），已忽略"})
        return []
    return [text for text in (str(w or "").strip() for w in raw) if text]


def _sanitize_failures(raw: Any, errors: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """failures 规整：None → []；非列表 → [] + 记 error；只保留对象元素。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append({"stage": "report", "category": "bad_failures",
                       "detail": f"failures 不是列表（{type(raw).__name__}），按空列表处理"})
        return []
    return [row for row in raw if isinstance(row, dict)]


# ---------------------------------------------------------------------------
# 代码校验器（纯函数；与 assistant/skills/research/pipeline.py 同口径内嵌实现）
# ---------------------------------------------------------------------------

def _truth_verdict_unsafe(text: Any) -> bool:
    """真假判定词闸：命中 ("是真的","是假的","属实","谣言为真","基本属实","不实")
    任一 → True（报告只述证据与传播风险，不判真假）。"""
    return bool(_TRUTH_VERDICT_RE.search(str(text or "")))


def _overclaim_unsafe(text: Any) -> bool:
    """过度断言词闸：命中 ("证明","足以说明","无疑是","铁证","实锤","盖棺定论")
    任一 → True（断论语气不给报告留出口）。"""
    return bool(_OVERCLAIM_RE.search(str(text or "")))


def _has_url(text: Any) -> bool:
    """URL 闸：模型自由文本里出现链接一律按"新增证据"处理（只许引用传入清单）。"""
    return bool(_URL_RE.search(str(text or "")))


def _guard_text(value: Any, kind: str, errors: List[Dict[str, str]]) -> Optional[str]:
    """安全闸 + 截断（LLM 自由文本进输出结构的唯一出口）。

    命中真假判定词/过度断言词/URL → 整条丢弃并记 error；空值 → None（缺字段由
    代码兜底，不算模型犯错，不记 error）；超长 → 截到 _CAPS[kind]。
    """
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    if _truth_verdict_unsafe(text) or _overclaim_unsafe(text) or _has_url(text):
        errors.append({"stage": "report", "category": "unsafe_text",
                       "detail": f"{kind} 含真假判定词/过度断言/URL，已丢弃：{text[:60]}"})
        return None
    return text[:_CAPS[kind]]


def _as_rows(raw: Any, field: str, errors: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    """LLM 数组字段 → dict 行列表；None 按空（缺字段不记 error），坏类型记 error。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append({"stage": "report", "category": "bad_llm_field",
                       "detail": f"{field} 不是数组，已按空处理"})
        return []
    return [row for row in raw if isinstance(row, dict)]


def _entry_id_from_ref(value: Any) -> Optional[int]:
    """条目引用 → 整数 id：兼容 79（整数）、"79"（数字字符串）、"E79"/"e79"
    （prompt 里的条目标签，大小写不敏感）。其他形状（布尔/空串/非数字/含杂字）→ None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text[0] in ("E", "e"):
            text = text[1:].strip()
        if not text:
            return None
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _filter_entry_ids(raw: Any, whitelist: set,
                      errors: List[Dict[str, str]]) -> List[int]:
    """entry_ids 白名单收敛：只保留本轮 entries 的真实落库 id；未知 id 记 error
    并移除（未落库条目在 user 文本里只占序号、不进白名单，引用即被移除）。

    模型既可写 prompt 里的标签（"E79"），也可能写裸整数或数字字符串（79/"79"）；
    统一归一为整数后按白名单校验、去重，未知/越界仍记 unknown_entry_id。"""
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append({"stage": "report", "category": "bad_llm_field",
                       "detail": "analysis.entry_ids 不是数组，已按空处理"})
        return []
    out: List[int] = []
    for item in raw:
        entry_id = _entry_id_from_ref(item)
        if entry_id is None or entry_id not in whitelist:
            errors.append({"stage": "report", "category": "unknown_entry_id",
                           "detail": "analysis 引用了不在本轮清单内的条目 id，"
                                     f"已移除：{item!r}"})
            continue
        if entry_id not in out:
            out.append(entry_id)
    return out


def _unpack_llm(result: Any) -> Tuple[Any, str]:
    """llm_fn 返回值 → (obj, err)。契约是 (obj, err) 二元组；容忍裸 dict；
    其他形状 → (None, 形状说明)。"""
    if isinstance(result, tuple) and len(result) == 2:
        obj, err = result
        return obj, str(err or "")
    if isinstance(result, dict):
        return result, ""
    return None, f"llm_bad_shape:{type(result).__name__}"


def _is_budget_error(error: str) -> bool:
    """识别共享 LLM 客户端的中英文时限耗尽错误，HTTP 503 始终按不可用处理。"""
    # 503 是服务端不可用，即使响应正文碰巧含有 budget 一词也不能误归为本地预算耗尽。
    if re.search(r"\b503\b", error):
        return False
    lowered = error.lower()
    return ("budget" in lowered or "时限预算" in error
            or ("预算" in error and any(word in error for word in ("耗尽", "用尽", "超出"))))


def _is_bad_output_error(error: str) -> bool:
    """识别"模型确实返回了，但正文不可用"的输出层错误（不是服务/连接/鉴权故障）。

    只认已知的输出失败文案，保守收敛：未知错误仍按 unavailable；预算类错误由
    `_is_budget_error` 先行接走。混合了 API 调用失败的错误保持 unavailable。
    """
    text = str(error or "")
    if "API 调用失败" in text or "API 客户端不可用" in text:
        return False
    markers = ("模型返回无法解析的JSON", "无法解析的JSON", "无法解析的 JSON",
               "模型未返回可用 JSON", "模型未返回可用JSON",
               "JSON 解析失败", "JSON解析失败", "模型未返回正文")
    return any(marker in text for marker in markers)


def _classify_llm_error(error: str) -> Tuple[str, str, str, str]:
    """把 llm_fn 的错误串归类成 (reason_code, reason_text, errors_category, llm_status)。

    语义对齐 mainline 10fe1a8（输出失败分类）：
      - 预算类 → budget_exhausted / llm_budget；
      - 真实 API/HTTP 失败优先 → unavailable / llm_http_error / llm_unavailable
        （混合错误里即使带“模型未返回正文/仅返回思考过程”也不能误归输出层）；
      - 模型有响应但正文无法解析（`_is_bad_output_error`）→ error / llm_bad_output，
        reason_code 按 err 文本细分 llm_truncated / llm_reasoning_only / llm_parse_error；
      - 形状不符（`llm_bad_shape:*`）→ unavailable / llm_bad_shape（不重试）；
      - 其他未知错误 → unavailable / llm_unavailable。
    """
    text = str(error or "")
    if _is_budget_error(text):
        return ("llm_budget", "模型调用预算已用尽", "llm_budget", "budget_exhausted")
    if (re.search(r"\bHTTP\s*\d{3}\b", text, re.I) or "API 调用失败" in text
            or "服务不可用" in text or "http" in text.lower()):
        # errors.category 沿用旧值 llm_unavailable（兼容旧读取方）；narrative.reason_code
        # 细分出 llm_http_error 供 UI/诊断区分。
        return ("llm_http_error", "模型服务 HTTP 调用失败", "llm_unavailable", "unavailable")
    if "bad_shape" in text:
        return ("llm_parse_error", "模型返回无法解析的 JSON", "llm_bad_shape", "unavailable")
    if _is_bad_output_error(text):
        if "finish_reason=length" in text or "截断" in text:
            return ("llm_truncated", "模型输出被截断（finish_reason=length）",
                    "llm_bad_output", "error")
        if "思考内容" in text or "reasoning_only" in text or "仅返回思考" in text:
            return ("llm_reasoning_only", "模型仅返回思考内容，无正文",
                    "llm_bad_output", "error")
        return ("llm_parse_error", "模型返回无法解析的 JSON", "llm_bad_output", "error")
    return ("llm_unavailable", "模型不可用", "llm_unavailable", "unavailable")


def _narrative_block(status: str, reason_code: str, reason_text: str,
                     attempts: int = 0) -> Dict[str, Any]:
    """narrative 块（status 复制 llm_status；reason_code 细分失败原因）。"""
    return {
        "status": status,
        "reason_code": reason_code,
        "reason_text": reason_text,
        "impact": "无影响" if status == "ok" else _NARRATIVE_IMPACT,
        "attempts": int(attempts),
    }


# ---------------------------------------------------------------------------
# 聚合纯函数（零 LLM；铁律：计数/分级/排序全部代码算）
# ---------------------------------------------------------------------------

def _query_hits(query: Dict[str, Any], group: List[Dict[str, Any]]) -> int:
    """单话题命中数：优先 query.hits；旧 runner 的 query.candidates 即 kept 数。"""
    hits = _as_int(query.get("hits"), None)
    if hits is None:
        hits = _as_int(query.get("candidates"), None)
    if hits is None:
        hits = len(group)
    return max(0, hits)


def _query_existing_hits(query: Dict[str, Any], hits: int,
                         group: List[Dict[str, Any]]) -> int:
    """单话题跨轮 URL 已见数：优先 query.existing_url_hits，否则 hits-新增数。"""
    existing = _as_int(query.get("existing_url_hits"), None)
    if existing is None:
        existing = max(0, hits - len(group))
    return max(0, existing)


def _topic_stat(query: Dict[str, Any], group: List[Dict[str, Any]]) -> Dict[str, Any]:
    """单个监控词的确定性统计（E/growth/growth_state/baseline/e_basis/漏斗/deep）。"""
    if "e" in query:
        e_val = _as_float(query.get("e"))
    else:
        e_val = None
    if e_val is None:
        for entry in group:
            e_val = _as_float(entry.get("e_score"))
            if e_val is not None:
                break
    has_baseline_key = "baseline_e" in query
    baseline: Optional[float] = None
    baseline_scan_id = _as_int(query.get("baseline_scan_id"), None)
    if has_baseline_key:
        baseline = _as_float(query.get("baseline_e"))
    else:
        for entry in group:
            prev = _as_float(entry.get("e_prev"))
            if prev is not None:
                baseline = prev
                break
    state = str(query.get("growth_state") or "").strip()
    if state not in _GROWTH_STATES:
        state = _growth_state(e_val, baseline)
    growth: Optional[float] = None
    if "growth" in query:
        growth = _as_float(query.get("growth"))
    elif e_val is not None and baseline not in (None, 0):
        growth = round((e_val - baseline) / baseline * 100.0, 2)
    if state in ("no_baseline", "unknown"):
        growth = None
    elif growth is None and state == "flat":
        growth = 0.0
    e_basis_raw = query.get("e_basis")
    if isinstance(e_basis_raw, dict):
        e_basis = dict(e_basis_raw)
    else:
        e_basis = {"x": None, "y": None, "z": None,
                   "quality": str(query.get("quality") or "missing"), "estimated": True}
    hits = _query_hits(query, group)
    existing = _query_existing_hits(query, hits, group)
    return {
        "query": _query_label(query),
        "e": None if e_val is None else round(e_val, 2),
        "growth": growth,
        "growth_state": state,
        "baseline_e": baseline,
        "baseline_scan_id": baseline_scan_id,
        "e_basis": e_basis,
        "candidates": len(group),
        "hits": hits,
        "existing_url_hits": existing,
        "max_risk_level": _max_risk_level(group),
        "top_titles": _top_titles(group),
        "deep": _deep_counts(group),
    }


def _group_growth(group: List[Dict[str, Any]]) -> float:
    """监控词环比：queries 没带 growth 时，用该词下条目的 e/e_prev 现算（旧助手保留）。"""
    for entry in group:
        e = _as_float(entry.get("e_score"))
        if e is None:
            continue
        return _growth_percent(e, _as_float(entry.get("e_prev")))
    return 0.0


def _max_risk_level(group: List[Dict[str, Any]]) -> str:
    """该监控词下条目的最高风险档；无条目 → notice（最低档，不夸大）。"""
    best = "notice"
    for entry in group:
        level = _risk_level_or_notice(entry.get("risk_level"))
        if _RISK_LEVELS.index(level) > _RISK_LEVELS.index(best):
            best = level
    return best


def _top_titles(group: List[Dict[str, Any]]) -> List[str]:
    """代表标题：风险档位最高、E 最高的前 3 条（各 ≤40 字；无标题条目跳过）。"""
    out: List[str] = []
    for entry in sorted(group, key=_rank_key):
        title = str(entry.get("title") or "").strip()
        if not title:
            continue
        out.append(title[:_TOP_TITLE_CHARS])
        if len(out) >= _TOP_TITLES:
            break
    return out


def _topic_stats(entries: List[Dict[str, Any]], queries: List[Dict[str, Any]],
                 growth_by_qid: Optional[Dict[str, float]] = None) -> List[Dict[str, Any]]:
    """分监控词统计（按 queries 顺序）：E/环比状态/候选命中/新增/跨轮已见/深查/deep。"""
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        grouped.setdefault(_qkey(entry.get("query_id")), []).append(entry)
    out: List[Dict[str, Any]] = []
    for query in queries:
        qid = _qkey(query.get("id"))
        group = grouped.get(qid, [])
        stat = _topic_stat(query, group)
        if growth_by_qid is not None:
            growth_by_qid[qid] = 0.0 if stat["growth"] is None else stat["growth"]
        out.append(stat)
    return out


def _highlights(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """重点条目：全部 entries 按（风险档降序, E 降序）取前 5。"""
    out: List[Dict[str, Any]] = []
    for entry in sorted(entries, key=_rank_key)[:_HIGHLIGHTS]:
        out.append({
            "entry_id": _as_int(entry.get("id"), None),
            "title": str(entry.get("title") or "").strip()[:_TITLE_CHARS],
            "risk_level": _risk_level_or_notice(entry.get("risk_level")),
            "e_score": _as_float(entry.get("e_score")),
            "verdict_label": str(entry.get("verdict_label") or "").strip(),
            "topic_domain": str(entry.get("topic_domain") or "").strip(),
        })
    return out


def _changes(counters: Dict[str, Any],
             prev_scan: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """与上一轮的计数差（legacy 四键，delta 口径保持不变）：prev 不是 dict → {}。"""
    if not isinstance(prev_scan, dict):
        return {}
    return {
        "prev_scan_id": _as_int(prev_scan.get("id", prev_scan.get("scan_id")), None),
        "candidates_delta": _as_int(counters.get("candidates"), 0)
        - _as_int(prev_scan.get("candidates"), 0),
        "verified_delta": _as_int(counters.get("verified"), 0)
        - _as_int(prev_scan.get("verified"), 0),
        "degraded_delta": _as_int(counters.get("degraded"), 0)
        - _as_int(prev_scan.get("degraded"), 0),
    }


def _degraded_by_stage(failures: List[Dict[str, Any]]) -> Dict[str, int]:
    """failures(stage/code) → 分阶段降级事件计数（缺 failures 时全 0）。"""
    out: Dict[str, int] = {key: 0 for key in _STAGE_KEYS}
    for row in failures or []:
        if not isinstance(row, dict):
            continue
        stage = str(row.get("stage") or "").strip().lower()
        code = str(row.get("code") or "").strip().lower()
        if stage == "provider":
            out["provider"] += 1
        elif stage == "verification":
            if code == "analysis_degraded":
                out["deep_degraded"] += 1
            else:
                out["deep_failed"] += 1
        elif stage == "dossier":
            out["dossier"] += 1
        elif stage == "query":
            out["query"] += 1
        elif stage == "scan":
            out["scan"] += 1
    return out


def _counts(entries: List[Dict[str, Any]], queries: List[Dict[str, Any]],
            counters: Dict[str, Any],
            by_stage: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """计数汇总：旧标量/分布 + 候选漏斗 + deep 漏斗 + 分阶段降级。"""
    risk = {level: 0 for level in _RISK_LEVELS}
    verdicts: Dict[str, int] = {}
    domains: Dict[str, int] = {}
    for entry in entries:
        risk[_risk_level_or_notice(entry.get("risk_level"))] += 1
        label = str(entry.get("verdict_label") or "").strip()
        if label:
            verdicts[label] = verdicts.get(label, 0) + 1
        domain = str(entry.get("topic_domain") or "").strip()
        if domain:
            domains[domain] = domains.get(domain, 0) + 1
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        grouped.setdefault(_qkey(entry.get("query_id")), []).append(entry)
    sum_hits = 0
    sum_existing = 0
    for query in queries:
        group = grouped.get(_qkey(query.get("id")), [])
        hits = _query_hits(query, group)
        sum_hits += hits
        sum_existing += _query_existing_hits(query, hits, group)
    deep = _deep_counts(entries)
    cand_legacy = _as_int(counters.get("candidates"), None)
    new_cand = _as_int(counters.get("new_candidates"), None)
    if new_cand is None:
        new_cand = cand_legacy if cand_legacy is not None else len(entries)
    if cand_legacy is None:
        cand_legacy = new_cand
    candidate_hits = _as_int(counters.get("candidate_hits"), None)
    if candidate_hits is None:
        candidate_hits = sum_hits if queries else cand_legacy
    existing = _as_int(counters.get("existing_url_hits"), None)
    if existing is None:
        existing = _as_int(counters.get("deduped"), None)
    if existing is None:
        existing = sum_existing
    deduped = _as_int(counters.get("deduped"), existing)
    stage = dict(by_stage or {key: 0 for key in _STAGE_KEYS})
    degraded = _as_int(counters.get("degraded"), None)
    if degraded is None:
        degraded = sum(stage.values())
    return {
        "queries": _as_int(counters.get("queries"), len(queries)),
        "candidates": cand_legacy,
        "verified": deep["executed"],
        "deduped": deduped,
        "degraded": degraded,
        "risk": risk,
        "verdicts": verdicts,
        "domains": domains,
        "candidate_hits": candidate_hits,
        "existing_url_hits": existing,
        "new_candidates": new_cand,
        "batch_url_deduped": _as_int(counters.get("batch_url_deduped"), 0),
        "fingerprint_deduped": _as_int(counters.get("fingerprint_deduped"), 0),
        "event_clusters": 0,
        "event_merged_entries": 0,
        "deep": deep,
        "degraded_by_stage": stage,
    }


def _empty_counts() -> Dict[str, Any]:
    """异常兜底用的合法空 counts（不调用 _counts，避免二次触发异常）。"""
    return {
        "queries": 0, "candidates": 0, "verified": 0, "deduped": 0, "degraded": 0,
        "risk": {level: 0 for level in _RISK_LEVELS}, "verdicts": {}, "domains": {},
        "candidate_hits": 0, "existing_url_hits": 0, "new_candidates": 0,
        "batch_url_deduped": 0, "fingerprint_deduped": 0,
        "event_clusters": 0, "event_merged_entries": 0,
        "deep": {key: 0 for key in _DEEP_KEYS},
        "degraded_by_stage": {key: 0 for key in _STAGE_KEYS},
    }


def _aggregate_gaps(counts: Dict[str, Any]) -> List[str]:
    """代码侧确定性缺口（legacy 文案；顶层 gaps 兼容用）。

    "候选远大于已深查且无降级"时只写确定性计数对比（典型是深查预算用尽），
    不替系统猜一个原因。结构化版本见 notices / data_quality。
    """
    gaps: List[str] = []
    if counts["degraded"] > 0:
        gaps.append(f"本轮有 {counts['degraded']} 次降级")
    if counts["degraded"] == 0 and counts["candidates"] > counts["verified"]:
        gaps.append(f"本轮 {counts['candidates']} 条候选中仅 {counts['verified']} 条完成深查，"
                    f"其余 {counts['candidates'] - counts['verified']} 条未进入深查")
    return gaps


# ---- comparison / data_quality / notices / events -------------------------

def _metric_direction(delta: int) -> str:
    if delta > 0:
        return "up"
    if delta < 0:
        return "down"
    return "flat"


def _comparison_metric(label: str, this: int, prev: int, key: str,
                       unit: str = "") -> Dict[str, Any]:
    """单个对比指标：this/prev/delta/direction/better/text（text 为成品中文句）。"""
    delta = this - prev
    direction = _metric_direction(delta)
    better = "neutral"
    if key == "degraded":
        if delta < 0:
            better = "good"
        elif delta > 0:
            better = "bad"
    if key == "degraded":
        if delta < 0:
            text = f"{label} {this}（上轮 {prev}，较上轮减少 {abs(delta)} 次，改善）"
        elif delta > 0:
            text = f"{label} {this}（上轮 {prev}，较上轮增加 {delta} 次，恶化）"
        else:
            text = f"{label} {this}（上轮 {prev}，持平）"
    else:
        if delta > 0:
            text = f"{label} {this}（上轮 {prev}，+{delta}；较上轮增加 {delta} {unit}）"
        elif delta < 0:
            text = f"{label} {this}（上轮 {prev}，{delta}；较上轮减少 {abs(delta)} {unit}）"
        else:
            text = f"{label} {this}（上轮 {prev}，持平）"
    return {"label": label, "this": this, "prev": prev, "delta": delta,
            "direction": direction, "better": better, "text": text}


def _comparison(*, scan_id: int, scan_status: str, counts: Dict[str, Any],
                prev_scan: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """与上一轮的结构化对比（additive；不改 legacy changes 四键）。"""
    this_queries = _as_int(counts.get("queries"), 0) or 0
    out: Dict[str, Any] = {
        "schema": 2,
        "available": False,
        "reason": "no_previous_scan",
        "prev_scan_id": None,
        "this_scan_id": scan_id,
        "prev_status": "",
        "this_status": str(scan_status or ""),
        "prev_queries": None,
        "this_queries": this_queries,
        "scope_changed": False,
        "comparable": False,
        "notes": [],
        "metrics": {},
    }
    if not isinstance(prev_scan, dict):
        out["notes"].append("无上一轮基准（首轮或上轮不可比）")
        return out
    prev_id = _as_int(prev_scan.get("id", prev_scan.get("scan_id")), None)
    prev_status = str(prev_scan.get("status") or "").strip()
    prev_queries = _as_int(prev_scan.get("queries"), None)
    out.update({"prev_scan_id": prev_id, "prev_status": prev_status,
                "prev_queries": prev_queries})
    if prev_status not in ("completed", "partial") or prev_queries == 0:
        out["reason"] = "previous_not_comparable"
        out["notes"].append("上一轮状态不是 completed/partial 或话题数为 0，不作为对比基准")
        return out
    prev_candidates = _as_int(prev_scan.get("candidates"), None)
    prev_verified = _as_int(prev_scan.get("verified"), None)
    prev_degraded = _as_int(prev_scan.get("degraded"), None)
    if prev_candidates is None or prev_verified is None or prev_degraded is None:
        out["reason"] = "previous_missing_counts"
        out["notes"].append("上一轮缺少可比的计数（candidates/verified/degraded），不做对比")
        return out
    this_candidates = _as_int(counts.get("new_candidates",
                                         counts.get("candidates", 0)), 0) or 0
    this_verified = _as_int(counts.get("verified"), 0) or 0
    this_degraded = _as_int(counts.get("degraded"), 0) or 0
    scope_changed = prev_queries is not None and prev_queries != this_queries
    notes: List[str] = []
    if scope_changed:
        notes.append(f"基准轮覆盖 {prev_queries} 个话题，本轮 {this_queries} 个话题；"
                     "总量差含范围变化，仅供趋势参考")
    if prev_status == "partial":
        notes.append("上一轮状态为 partial（部分完成），对比仅供参考")
    if scope_changed:
        comparable: Any = "scope_changed"
        reason = "scope_changed"
    elif prev_status == "partial":
        comparable = "previous_partial"
        reason = "previous_partial"
    else:
        comparable = True
        reason = "ok"
    out.update({
        "available": True,
        "reason": reason,
        "scope_changed": bool(scope_changed),
        "comparable": comparable,
        "notes": notes,
        "metrics": {
            "candidates": _comparison_metric("候选新增", this_candidates,
                                             prev_candidates, "candidates", "条"),
            "verified": _comparison_metric("深查执行", this_verified,
                                           prev_verified, "verified", "条"),
            "degraded": _comparison_metric("降级事件", this_degraded,
                                           prev_degraded, "degraded"),
        },
    })
    return out


def _data_quality(*, counts: Dict[str, Any], entries: List[Dict[str, Any]],
                  warnings_count: int) -> Dict[str, Any]:
    """数据完整性维度：ok / degraded / insufficient + 覆盖与受影响条目。"""
    deep = counts.get("deep") or {key: 0 for key in _DEEP_KEYS}
    stage = counts.get("degraded_by_stage") or {key: 0 for key in _STAGE_KEYS}
    degraded_events = _as_int(counts.get("degraded"), 0) or 0
    if degraded_events == 0:
        status = "ok"
    elif entries:
        status = "degraded"
    else:
        status = "insufficient"
    affected: List[int] = []
    for entry in entries:
        ds = _entry_deep_status(entry)
        status_v = str(entry.get("status") or "").strip()
        if ds in ("degraded", "deadline_exhausted") or status_v == "verify_failed":
            entry_id = _as_int(entry.get("id"), None)
            if entry_id is not None and entry_id not in affected:
                affected.append(entry_id)
    return {
        "status": status,
        "degraded_events": degraded_events,
        "by_stage": dict(stage),
        "affected_entries": sorted(affected),
        "warnings_count": int(warnings_count),
        "coverage": {
            "candidates": _as_int(counts.get("candidates"), 0) or 0,
            "deep_triggered": deep.get("triggered", 0),
            "deep_executed": deep.get("executed", 0),
            "deep_completed": deep.get("completed", 0),
            "deep_degraded": deep.get("degraded", 0),
            "deep_failed": deep.get("failed", 0),
            "not_triggered": deep.get("not_triggered", 0),
        },
    }


def _notices(*, counts: Dict[str, Any], entries: List[Dict[str, Any]],
             narrative: Dict[str, Any]) -> List[Dict[str, Any]]:
    """结构化提示：来源/深查/建档/查询降级、覆盖缺口、叙述未生成。"""
    out: List[Dict[str, Any]] = []
    deep = counts.get("deep") or {key: 0 for key in _DEEP_KEYS}
    stage = counts.get("degraded_by_stage") or {key: 0 for key in _STAGE_KEYS}
    degraded_ids: List[int] = []
    failed_ids: List[int] = []
    for entry in entries:
        eid = _as_int(entry.get("id"), None)
        ds = _entry_deep_status(entry)
        if ds == "degraded" and eid is not None:
            degraded_ids.append(eid)
        if (ds == "failed" or str(entry.get("status") or "") == "verify_failed") \
                and eid is not None:
            failed_ids.append(eid)
    n_provider = _as_int(stage.get("provider"), 0) or 0
    if n_provider > 0:
        out.append({"code": "source_degraded", "severity": "warning",
                    "stage": "provider", "count": n_provider,
                    "message": f"来源降级 {n_provider} 次：部分检索来源本次不可用，已有候选照常纳入"})
    n_dd = max(int(deep.get("degraded", 0) or 0), _as_int(stage.get("deep_degraded"), 0) or 0)
    if n_dd > 0:
        item: Dict[str, Any] = {"code": "deep_degraded", "severity": "warning",
                                "stage": "deep", "count": n_dd,
                                "message": f"深查降级 {n_dd} 条：产出标签但不计入有效核查，结论可信度受限"}
        if degraded_ids:
            item["entry_ids"] = sorted(set(degraded_ids))
        out.append(item)
    n_df = max(int(deep.get("failed", 0) or 0), _as_int(stage.get("deep_failed"), 0) or 0)
    if n_df > 0:
        item = {"code": "deep_failed", "severity": "warning", "stage": "deep",
                "count": n_df, "message": f"深查失败 {n_df} 条：未产出可用核查结论"}
        if failed_ids:
            item["entry_ids"] = sorted(set(failed_ids))
        out.append(item)
    n_dossier = _as_int(stage.get("dossier"), 0) or 0
    if n_dossier > 0:
        out.append({"code": "dossier_error", "severity": "warning",
                    "stage": "dossier", "count": n_dossier,
                    "message": f"建档失败 {n_dossier} 次：深查结论未能写入档案，仅保留本轮结果"})
    n_query = _as_int(stage.get("query"), 0) or 0
    if n_query > 0:
        out.append({"code": "query_degraded", "severity": "warning",
                    "stage": "query", "count": n_query,
                    "message": f"监控词处理降级 {n_query} 次：相关话题本轮结果可能不完整"})
    total_candidates = len(entries) if entries else (_as_int(counts.get("candidates"), 0) or 0)
    executed = int(deep.get("executed", 0) or 0)
    gap_count = max(0, total_candidates - executed)
    if gap_count > 0:
        out.append({"code": "deep_coverage_gap", "severity": "info",
                    "stage": "report", "count": gap_count,
                    "message": f"覆盖缺口：本轮 {total_candidates} 条候选中仅 {executed} 条完成深查执行，"
                               f"其余 {gap_count} 条未深查或未执行深查"})
    if isinstance(narrative, dict) and str(narrative.get("status") or "") != "ok":
        out.append({"code": "narrative_unavailable", "severity": "info",
                    "stage": "report", "count": 1,
                    "message": f"叙述总结未生成（{narrative.get('reason_text', '模型不可用')}）；"
                               "计数与来源事实为代码汇总，仍有效"})
    return out


def _cluster_events(entries: List[Dict[str, Any]], queries: List[Dict[str, Any]],
                    errors: List[Dict[str, str]]) -> Dict[str, Any]:
    """调用 W7 events.cluster_events（try import；失败 events=[] 并记 error）。"""
    result: Dict[str, Any] = {"by_qid": {}, "events": [], "pages": {}}
    try:
        from mylocalai.platform.events import cluster_events
    except Exception as exc:  # noqa: BLE001  模块缺失/导入失败只影响事件视图
        errors.append({"stage": "report", "category": "events_unavailable",
                       "detail": f"事件聚类模块不可用：{type(exc).__name__}"})
        return result
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        grouped.setdefault(_qkey(entry.get("query_id")), []).append(entry)
    for query in queries:
        qid = _qkey(query.get("id"))
        group = grouped.get(qid, [])
        name = _query_label(query)
        result["by_qid"].setdefault(qid, [])
        if not group:
            continue
        try:
            clustered = cluster_events(group, name)
        except Exception as exc:  # noqa: BLE001  单话题聚类失败不拖垮报告
            errors.append({"stage": "report", "category": "events_failed",
                           "detail": f"事件聚类失败：{type(exc).__name__}"})
            continue
        events = clustered.get("events") if isinstance(clustered, dict) else []
        pages = clustered.get("pages") if isinstance(clustered, dict) else []
        if isinstance(events, list):
            result["by_qid"][qid] = events
            result["events"].extend(events)
        if isinstance(pages, list):
            for page in pages:
                if not isinstance(page, dict):
                    continue
                eid = _as_int(page.get("entry_id"), None)
                kind = str(page.get("page_kind") or "").strip()
                if eid is not None and kind:
                    result["pages"][eid] = kind
    return result


# ---------------------------------------------------------------------------
# 确定性兜底叙述（LLM 非 ok / 某话题缺失 topic_report 时使用）
# ---------------------------------------------------------------------------

def _fallback_topic_report(query_name: str, group: List[Dict[str, Any]],
                           stat: Dict[str, Any], counts: Dict[str, Any],
                           comparison: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """确定性 topic_report（source=code_fallback）：六段叙述字段不再为空。"""
    deep = stat.get("deep") if isinstance(stat.get("deep"), dict) else _deep_counts(group)
    n = len(group)
    e_value = stat.get("e")
    e_txt = "未提供" if e_value is None else f"{e_value:.2f}"
    state = str(stat.get("growth_state") or "unknown")
    state_txt = _GROWTH_STATE_LABELS.get(state, "未知")
    growth = _as_float(stat.get("growth"))
    executed = int(deep.get("executed", 0) or 0)
    completed = int(deep.get("completed", 0) or 0)
    degraded_n = int(deep.get("degraded", 0) or 0)
    with_claim = int(deep.get("with_claim", 0) or 0)
    unverified = max(0, n - executed)
    risk_dist = {level: 0 for level in _RISK_LEVELS}
    for entry in group:
        risk_dist[_risk_level_or_notice(entry.get("risk_level"))] += 1
    top_risk = _risk_labels().get(_risk_level_or_notice(stat.get("max_risk_level")), "关注")
    # --- opinions ---
    if n == 0:
        opinion_text = "本轮该话题无新增候选，未形成可归纳的观点；不能据此判断内容可信度。"
    else:
        present = [lv for lv in _RISK_LEVELS if risk_dist.get(lv, 0) > 0]
        if len(present) == 1:
            risk_txt = f"风险档全部为 {_risk_labels().get(present[0], present[0])}"
        else:
            risk_txt = ("风险档分布为 " + "、".join(
                f"{_risk_labels().get(lv, lv)} {risk_dist[lv]} 条"
                for lv in reversed(_RISK_LEVELS) if risk_dist.get(lv, 0) > 0))
        opinion_text = (f"本轮 {n} 条候选均为同一话题的不同报道/来源；{risk_txt}；"
                        f"但 {unverified}/{n} 未深查，不能据此判断内容可信度。")
    opinions = [{"text": opinion_text, "entry_ids": [], "source": "code_fallback"}]
    # --- conclusion ---
    hits = int(stat.get("hits", n) or 0)
    conclusion = (f"{query_name}：本轮新增 {n} 条，命中 {hits} 条；"
                  f"话题热度代理 E={e_txt}（环比状态 {state_txt}）；最高传播风险 {top_risk}；"
                  f"深查执行/完成/降级 {executed}/{completed}/{degraded_n}，有效核查 {with_claim}。")
    # --- key_findings ---
    key_findings: List[Dict[str, Any]] = []
    for entry in sorted(group, key=_rank_key)[:_FALLBACK_FINDINGS]:
        title = str(entry.get("title") or "").strip()
        if not title:
            continue
        domain = str(entry.get("domain") or "").strip() or "未提供"
        tier = _entry_tier(entry)
        eid = _as_int(entry.get("id"), None)
        key_findings.append({
            "text": f"《{title[:_TITLE_CHARS]}》（{domain}，{tier}）",
            "entry_ids": [eid] if eid is not None else [],
            "source": "code_fallback",
        })
    # --- insights: trends / comparisons / problems ---
    if state == "no_baseline":
        trend_text = f"话题热度代理 E={e_txt}，暂无历史基准，无法判断较上轮变化。"
    elif state == "up":
        trend_text = (f"话题热度代理 E={e_txt}，较上轮上升 {growth:g}%。"
                      if growth is not None else f"话题热度代理 E={e_txt}，较上轮上升。")
    elif state == "down":
        trend_text = (f"话题热度代理 E={e_txt}，较上轮下降 {abs(growth):g}%。"
                      if growth is not None else f"话题热度代理 E={e_txt}，较上轮下降。")
    elif state == "flat":
        trend_text = f"话题热度代理 E={e_txt}，较上轮持平。"
    else:
        trend_text = f"话题热度代理 E={e_txt}，缺少可比的本轮热度估计，趋势未知。"
    comp = comparison if isinstance(comparison, dict) else {}
    if comp.get("available"):
        cand = (comp.get("metrics") or {}).get("candidates") or {}
        comp_text = f"跨轮比较：{cand.get('text', '')}"
        if comp.get("scope_changed"):
            comp_text += f"；基准轮覆盖 {comp.get('prev_queries')} 个话题，本轮 {comp.get('this_queries')} 个，范围不同，仅供参考。"
        else:
            comp_text += "。"
        if comp.get("reason") == "previous_partial":
            comp_text += "上一轮部分完成，对比仅供参考。"
    else:
        reason = str(comp.get("reason") or "no_previous_scan")
        mapping = {
            "no_previous_scan": "本轮无上一轮基准，未做跨轮对比。",
            "previous_not_comparable": "上一轮状态不可比，未做跨轮对比。",
            "previous_missing_counts": "上一轮缺少可比计数，未做跨轮对比。",
        }
        comp_text = mapping.get(reason, "未做跨轮对比。")
    problem_text = f"覆盖率缺口：有效核查 {with_claim} 条、未深查 {unverified} 条。"
    if degraded_n > 0:
        problem_text += f"深查降级 {degraded_n} 条不计入有效核查。"
    return {
        "query": query_name,
        "source": "code_fallback",
        "conclusion": conclusion,
        "key_findings": key_findings,
        "opinions": opinions,
        "trends": [{"text": trend_text, "entry_ids": [], "source": "code_fallback"}],
        "comparisons": [{"text": comp_text, "entry_ids": [], "source": "code_fallback"}],
        "causes": [],
        "impacts": [],
        "problems": [{"text": problem_text, "entry_ids": [], "source": "code_fallback"}],
        "opportunities": [],
        "entry_ids": [eid for eid in (_as_int(e.get("id"), None) for e in group)
                      if eid is not None],
    }


def _fallback_followups(entries: List[Dict[str, Any]], deep: Dict[str, Any],
                        by_stage: Dict[str, Any]) -> List[str]:
    """由 coverage 缺口 / 降级事件生成确定性 followups（最多 3 条）。"""
    if not entries:
        return []
    out: List[str] = []
    unverified = max(0, len(entries) - int(deep.get("executed", 0) or 0))
    if unverified > 0:
        out.append(f"对 {unverified} 条未深查候选补充核查")
    if int(deep.get("degraded", 0) or 0) > 0:
        out.append(f"复核 {int(deep.get('degraded', 0))} 条深查降级结论的可用性")
    if int(deep.get("failed", 0) or 0) > 0:
        out.append(f"排查 {int(deep.get('failed', 0))} 条深查失败原因并在下轮重试")
    if len(out) < _FALLBACK_FOLLOWUPS:
        out.append("关注下轮热度变化")
    if len(out) < _FALLBACK_FOLLOWUPS and int(by_stage.get("provider", 0) or 0) > 0:
        out.append("关注降级来源在下一轮的恢复情况")
    return out[:_FALLBACK_FOLLOWUPS]


# ---------------------------------------------------------------------------
# 主类
# ---------------------------------------------------------------------------

class PatrolReport:
    """巡检报告技能（契约冻结）：一轮巡检 → 结构化报告 payload。

    参数：
      rules   report 段 dict（**不是**整份平台规则）；缺省用内置默认
              （DEFAULT_REPORT_RULES，与 platform/rules.py 同值），越界值夹取。
      llm_fn  (system, user) -> (obj, err)；缺省 _default_llm_fn（chat_json 适配，
              temperature=0、max_tokens=rules["max_tokens"]、extra_params={}（显式
              关闭 reasoning）、namespace="platform_report"）；import 失败/调用异常都不抛。
      clock   () -> ISO 本地时间串；缺省 datetime.now().astimezone()
              .isoformat(timespec="seconds")。

    build() 永不抛：任何失败都落成 llm_status / narrative / errors / gaps，
    绝不为有输出而编。
    """

    def __init__(self, *, rules: Optional[Dict[str, Any]] = None,
                 llm_fn: Optional[Callable[[str, str], Tuple[Any, Any]]] = None,
                 clock: Optional[Callable[[], str]] = None) -> None:
        self.rules = _coerce_report_rules(rules)
        self.llm_fn = llm_fn or self._default_llm_fn
        self.clock = clock or _default_clock

    # ---- 入口 ----

    def build(self, *, scan_id: Any, scan_status: Any, entries: Any, queries: Any,
              counters: Any, warnings: Any = None, prev_scan: Any = None,
              cancel_check: Optional[Callable[[], bool]] = None,
              failures: Optional[list] = None) -> Dict[str, Any]:
        """生成一轮巡检报告 payload。**永不抛异常**（契约冻结）。

        入参形状（runner 现状/新契约，字段可能缺）：
          entries  [{"query_id","title","url","domain","topic_domain",...,"id"
                    (落库后有，未落库为缺), "snippet","domain_tier","published_at",
                    "first_seen_at","seen_count","is_new_this_scan","deep_status",
                    "deep_trigger","spread_risk_score","spread_risk_factors",...}]
          queries  [{"id","query","e","candidates","hits","existing_url_hits",
                    "growth","growth_state","baseline_e","baseline_scan_id",
                    "e_basis",...}]
          counters {"queries","candidates","verified","deduped","degraded",
                    "candidate_hits","existing_url_hits","new_candidates",
                    "batch_url_deduped","fingerprint_deduped"}
          prev_scan 上一轮 scan_runs 行（dict，含 status/queries/candidates/
                    verified/degraded）
          warnings  runner 的告警列表，原样并入 legacy gaps（前缀「巡检告警：」）
          failures  runner 的 failures 列表（stage/code），用于 data_quality/notices
        """
        try:
            return self._build(scan_id=scan_id, scan_status=scan_status, entries=entries,
                               queries=queries, counters=counters, warnings=warnings,
                               prev_scan=prev_scan, cancel_check=cancel_check,
                               failures=failures)
        except Exception as exc:  # noqa: BLE001  最后的保险：任何意外都不炸调用方
            return self._emergency_payload(scan_id, scan_status, exc)

    def _build(self, *, scan_id: Any, scan_status: Any, entries: Any, queries: Any,
               counters: Any, warnings: Any, prev_scan: Any,
               cancel_check: Optional[Callable[[], bool]],
               failures: Any = None) -> Dict[str, Any]:
        """build 主体（异常由 build 的兜底出口接管）。"""
        errors: List[Dict[str, str]] = []
        gaps: List[str] = []
        data_gaps: List[str] = []
        as_of = self._now()
        scan_id_v = _coerce_scan_id(scan_id, errors)
        scan_status_v = str(scan_status or "").strip()
        entries_s = _sanitize_entries(entries, errors)
        queries_s = _sanitize_queries(queries, errors)
        known_query_ids = {_qkey(query.get("id")) for query in queries_s}
        scoped_entries = [entry for entry in entries_s
                          if _qkey(entry.get("query_id")) in known_query_ids]
        excluded_entries = len(entries_s) - len(scoped_entries)
        if excluded_entries:
            # Keep diagnostics structural and count-only: query ids and entry fields
            # may contain external text and must not be copied into errors or gaps.
            errors.append({"stage": "report", "category": "entry_unknown_query",
                           "detail": f"{excluded_entries} 条目引用了当前清单外的话题，已排除"})
            gaps.append(f"{excluded_entries} 条目因话题归属不在当前清单中已排除")
            data_gaps.append(f"{excluded_entries} 条目因话题归属不在当前清单中已排除")
        entries_s = scoped_entries
        counters_s = _sanitize_counters(counters, errors)
        prev_s = _sanitize_prev_scan(prev_scan, errors)
        warn_list = _sanitize_warnings(warnings, errors)
        failures_s = _sanitize_failures(failures, errors)

        events_info = _cluster_events(entries_s, queries_s, errors)
        agg = self._aggregate(entries_s, queries_s, counters_s, prev_s,
                              failures_s, events_info)
        counts = agg["counts"]
        agg["comparison"] = _comparison(scan_id=scan_id_v, scan_status=scan_status_v,
                                        counts=counts, prev_scan=prev_s)
        gaps.extend(agg["gaps"])
        for text in warn_list:
            gaps.append(f"巡检告警：{text}")

        meta: Dict[str, Any] = {}
        llm_status, fields = self._narrate(
            entries=entries_s, queries=queries_s, counts=counts,
            topic_stats=agg["topic_stats"], growth_by_qid=agg["growth_by_qid"],
            cancel_check=cancel_check, errors=errors, gaps=gaps, meta=meta)
        narrative = _narrative_block(
            llm_status, str(meta.get("reason_code") or _default_reason_code(llm_status)),
            str(meta.get("reason_text") or _default_reason_text(llm_status)),
            int(meta.get("attempts") or 0))
        narrative_source = "llm" if llm_status == "ok" else "code_fallback"

        comparison = agg["comparison"]
        topic_reports = list(fields.get("topic_reports") or [])
        topics = agg["topic_stats"]
        reported = {str(row.get("query") or "") for row in topic_reports
                    if isinstance(row, dict)}
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for entry in entries_s:
            grouped.setdefault(_qkey(entry.get("query_id")), []).append(entry)
        for query, stat in zip(queries_s, topics):
            name = _query_label(query)
            if name in reported:
                continue
            group = grouped.get(_qkey(query.get("id")), [])
            topic_reports.append(_fallback_topic_report(
                name, group, stat, counts, comparison))
            reported.add(name)

        deep = counts["deep"]
        followups = list(fields.get("followups") or [])
        if not followups:
            followups = _fallback_followups(entries_s, deep, counts["degraded_by_stage"])
        data_quality = _data_quality(counts=counts, entries=entries_s,
                                     warnings_count=len(warn_list))
        notices = _notices(counts=counts, entries=entries_s, narrative=narrative)
        title = fields.get("title") or f"第 {scan_id_v} 轮巡检报告"
        summary = fields.get("summary") or _fallback_summary(counts)

        payload_sections = self._sections(
            scan_id=scan_id_v, as_of=as_of, scan_status=scan_status_v,
            title=title, summary=summary, entries=entries_s, queries=queries_s,
            counts=counts, topic_stats=topics, changes=agg["changes"],
            topic_reports=topic_reports, gaps=gaps,
            followups=followups, comparison=comparison, notices=notices,
            data_quality=data_quality, narrative=narrative,
            events_by_qid=events_info.get("by_qid", {}),
            events_all=events_info.get("events", []),
            pages_by_entry=events_info.get("pages", {}),
            narrative_source=narrative_source, data_gaps=data_gaps)
        return {
            "report_schema": REPORT_SCHEMA,
            "scan_id": scan_id_v,
            "as_of": as_of,
            "scan_status": scan_status_v,
            "llm_status": llm_status,
            "narrative_source": narrative_source,
            "title": title,
            "summary": summary,
            "counts": counts,
            "topic_stats": topics,
            "highlights": agg["highlights"],
            "changes": agg["changes"],
            "comparison": comparison,
            "data_quality": data_quality,
            "notices": notices,
            "narrative": narrative,
            "events": list(events_info.get("events", [])),
            "topic_notes": fields.get("topic_notes", []),
            "analysis": fields.get("analysis", []),
            "risks": fields.get("risks", "") or "",
            "followups": followups,
            # Additive field: legacy top-level payload keys remain unchanged.
            "sections": payload_sections,
            "gaps": gaps,
            "errors": errors,
        }

    def _emergency_payload(self, scan_id: Any, scan_status: Any,
                           exc: BaseException) -> Dict[str, Any]:
        """意外异常的兜底出口：合法空结果（schema 2 完整形状）+ 如实标注。"""
        scan_id_v = _coerce_scan_id(scan_id, [])
        as_of = self._now()
        status_v = str(scan_status or "").strip()
        counts = _empty_counts()
        narrative = _narrative_block("error", "llm_exception", "报告生成遇到未预期异常", 0)
        notice = [{"code": "narrative_unavailable", "severity": "info", "stage": "report",
                   "count": 1,
                   "message": "叙述总结未生成（报告生成遇到未预期异常）；计数与来源事实为代码汇总，仍有效"}]
        data_quality = _data_quality(counts=counts, entries=[], warnings_count=0)
        comparison = _comparison(scan_id=scan_id_v, scan_status=status_v,
                                 counts=counts, prev_scan=None)
        gap_text = f"报告生成遇到未预期异常（{type(exc).__name__}），仅输出代码汇总空壳"
        sections = self._sections(
            scan_id=scan_id_v, as_of=as_of, scan_status=status_v,
            title=f"第 {scan_id_v} 轮巡检报告", summary=_fallback_summary(counts),
            entries=[], queries=[], counts=counts, topic_stats=[], changes={},
            topic_reports=[], gaps=[gap_text], followups=[], comparison=comparison,
            notices=notice, data_quality=data_quality, narrative=narrative,
            events_by_qid={}, events_all=[], pages_by_entry={},
            narrative_source="code_fallback", data_gaps=[])
        return {
            "report_schema": REPORT_SCHEMA,
            "scan_id": scan_id_v,
            "as_of": as_of,
            "scan_status": status_v,
            "llm_status": "error",
            "narrative_source": "code_fallback",
            "title": f"第 {scan_id_v} 轮巡检报告",
            "summary": _fallback_summary(counts),
            "counts": counts,
            "topic_stats": [],
            "highlights": [],
            "changes": {},
            "comparison": comparison,
            "data_quality": data_quality,
            "notices": notice,
            "narrative": narrative,
            "events": [],
            "topic_notes": [],
            "analysis": [],
            "risks": "",
            "followups": [],
            "sections": sections,
            "gaps": [gap_text],
            "errors": [{"stage": "report", "category": "unexpected_exception",
                        "detail": f"{type(exc).__name__}: {exc}"}],
        }

    # ---- (1) 聚合：纯代码，零 LLM ----

    def _aggregate(self, entries: List[Dict[str, Any]], queries: List[Dict[str, Any]],
                   counters: Dict[str, Any],
                   prev_scan: Optional[Dict[str, Any]],
                   failures: Optional[List[Dict[str, Any]]] = None,
                   events_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """纯代码汇总（零 LLM）。返回 counts/topic_stats/highlights/changes/
        comparison/gaps/growth_by_qid。"""
        growth_by_qid: Dict[str, float] = {}
        by_stage = _degraded_by_stage(failures or [])
        topic_stats = _topic_stats(entries, queries, growth_by_qid)
        counts = _counts(entries, queries, counters, by_stage)
        events_all = (events_info or {}).get("events") or []
        counts["event_clusters"] = len(events_all)
        merged = 0
        for event in events_all:
            if isinstance(event, dict):
                count = _as_int(event.get("entry_count"), None)
                if count is None:
                    ids = event.get("entry_ids")
                    count = len(ids) if isinstance(ids, list) else 1
                merged += max(0, count - 1)
        counts["event_merged_entries"] = merged
        return {
            "counts": counts,
            "topic_stats": topic_stats,
            "highlights": _highlights(entries),
            "changes": _changes(counters, prev_scan),
            "comparison": _comparison(
                scan_id=_as_int(counters.get("_scan_id"), 0) or 0,
                scan_status="", counts=counts, prev_scan=prev_scan),
            "gaps": _aggregate_gaps(counts),
            "growth_by_qid": growth_by_qid,
        }

    def _sections(self, *, scan_id: int, as_of: str, scan_status: str,
                  title: str, summary: str, entries: List[Dict[str, Any]],
                  queries: List[Dict[str, Any]], counts: Dict[str, Any],
                  topic_stats: List[Dict[str, Any]], changes: Dict[str, Any],
                  topic_reports: List[Dict[str, Any]], gaps: List[str],
                  followups: List[str], comparison: Optional[Dict[str, Any]] = None,
                  notices: Optional[List[Dict[str, Any]]] = None,
                  data_quality: Optional[Dict[str, Any]] = None,
                  narrative: Optional[Dict[str, Any]] = None,
                  events_by_qid: Optional[Dict[str, List[Dict[str, Any]]]] = None,
                  events_all: Optional[List[Dict[str, Any]]] = None,
                  pages_by_entry: Optional[Dict[int, str]] = None,
                  narrative_source: str = "llm",
                  data_gaps: Optional[List[str]] = None) -> Dict[str, Any]:
        """Build the additive six-section report, keeping records topic-scoped."""
        comparison = comparison if isinstance(comparison, dict) else {}
        notices = notices if isinstance(notices, list) else []
        events_by_qid = events_by_qid if isinstance(events_by_qid, dict) else {}
        events_all = events_all if isinstance(events_all, list) else []
        pages_by_entry = pages_by_entry if isinstance(pages_by_entry, dict) else {}
        data_gaps_out: List[str] = list(data_gaps or [])
        query_names = [str(q.get("query") or "").strip() for q in queries
                       if str(q.get("query") or "").strip()]
        stats_by_query = {str(row.get("query") or ""): row for row in topic_stats
                          if str(row.get("query") or "") in query_names}
        narratives = {str(row.get("query") or ""): row for row in topic_reports
                      if isinstance(row, dict) and str(row.get("query") or "") in query_names}
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for entry in entries:
            grouped.setdefault(_qkey(entry.get("query_id")), []).append(entry)
        seen_names: set = set()
        topic_rows: List[Dict[str, Any]] = []
        conclusions: List[Dict[str, Any]] = []
        findings: List[Dict[str, Any]] = []
        insights: List[Dict[str, Any]] = []
        for query_row in queries:
            query = str(query_row.get("query") or "").strip()
            if not query or query in seen_names:
                continue
            seen_names.add(query)
            qid = _qkey(query_row.get("id"))
            topic_entries = grouped.get(qid, [])
            stat = stats_by_query.get(query)
            if not isinstance(stat, dict):
                stat = _topic_stat(query_row, topic_entries)
            narrative_row = narratives.get(query)
            if not isinstance(narrative_row, dict) or not narrative_row:
                narrative_row = _fallback_topic_report(
                    query, topic_entries, stat, counts, comparison)
            row_source = str(narrative_row.get("source") or "llm")
            # 字段级兜底：LLM 成功但某话题的 topic_report 缺失/某些字段为空时，
            # 只用确定性 fallback 补空字段（已有 LLM 内容原样保留，source 逐项标注）。
            conclusion_source = row_source
            if row_source != "code_fallback":
                fallback_row = _fallback_topic_report(
                    query, topic_entries, stat, counts, comparison)
                narrative_row = dict(narrative_row)
                if not str(narrative_row.get("conclusion") or "").strip():
                    narrative_row["conclusion"] = fallback_row["conclusion"]
                    conclusion_source = "code_fallback"
                for field in ("key_findings", "opinions", "trends",
                              "comparisons", "problems"):
                    values = narrative_row.get(field)
                    if not isinstance(values, list) or not values:
                        narrative_row[field] = fallback_row[field]
            deep = stat.get("deep") if isinstance(stat.get("deep"), dict) else _deep_counts(topic_entries)
            e_value = stat.get("e")
            growth = stat.get("growth")
            growth_state = str(stat.get("growth_state") or "unknown")
            topic_risk = {level: 0 for level in _RISK_LEVELS}
            for entry in topic_entries:
                topic_risk[_risk_level_or_notice(entry.get("risk_level"))] += 1
            facts: List[Dict[str, Any]] = []
            for entry in topic_entries:
                entry_id = _as_int(entry.get("id"), None)
                published = _published_raw(entry)
                first_seen = _first_seen_raw(entry)
                tier = _entry_tier(entry)
                reasons_raw = entry.get("risk_reasons")
                reasons = ([str(r).strip() for r in reasons_raw if str(r or "").strip()]
                           if isinstance(reasons_raw, list) else [])
                factors_raw = entry.get("spread_risk_factors")
                facts.append({
                    "entry_id": entry_id,
                    "title": str(entry.get("title") or "未提供"),
                    "source_domain": str(entry.get("domain") or "未提供"),
                    "source_tier": tier,
                    "tier_rank": _tier_rank(tier),
                    "discovered_at": str(entry.get("discovered_at") or "未提供"),
                    "published_at": published or "未提供",
                    "first_seen_at": first_seen or "未提供",
                    "snippet": _entry_snippet(entry) or "未提供",
                    "risk_reasons": reasons,
                    "risk_level": _risk_level_or_notice(entry.get("risk_level")),
                    "spread_risk_score": _as_float(entry.get("spread_risk_score")),
                    "spread_risk_factors": dict(factors_raw) if isinstance(factors_raw, dict) else {},
                    "deep_status": _entry_deep_status(entry),
                    "deep_check_label": str(entry.get("verdict_label") or "未深查/未提供"),
                    "verdict_label": str(entry.get("verdict_label") or ""),
                    "risk_score": _as_float(entry.get("risk_score")),
                    "e_score": _as_float(entry.get("e_score")),
                    "is_new_this_scan": bool(entry.get("is_new_this_scan", True)),
                    "seen_count": _as_int(entry.get("seen_count"), 1) or 1,
                    "recency_bucket": _recency_bucket(published, as_of),
                    "source_note": "来源条目记录，非独立事实核验",
                })
                if entry_id is not None and pages_by_entry.get(entry_id):
                    facts[-1]["page_kind"] = pages_by_entry[entry_id]
            opinions = []
            for item in narrative_row.get("opinions", []) or []:
                if isinstance(item, dict):
                    copy = dict(item)
                    copy.setdefault("source", row_source)
                    opinions.append(copy)
                elif str(item).strip():
                    opinions.append({"text": str(item), "entry_ids": [],
                                     "source": row_source})
            topic_rows.append({
                "query": query,
                "metrics": {
                    "e": e_value if e_value is not None else "未提供",
                    "e_scope": "topic",
                    "e_basis": dict(stat.get("e_basis") or {}),
                    "growth_percent": growth if growth is not None else None,
                    "growth_state": growth_state,
                    "baseline_e": stat.get("baseline_e"),
                    "baseline_scan_id": stat.get("baseline_scan_id"),
                    "candidates": stat.get("candidates", len(topic_entries)),
                    "hits": stat.get("hits", len(topic_entries)),
                    "existing_url_hits": stat.get("existing_url_hits", 0),
                    "verified": deep.get("executed", 0),
                    "with_claim": deep.get("with_claim", 0),
                    "deep": dict(deep),
                    "max_risk_level": (stat.get("max_risk_level")
                                       or _max_risk_level(topic_entries)),
                    "risk_scope": "topic",
                    "risk_distribution": topic_risk,
                },
                "facts": facts,
                "key_events": [],
                "events": list(events_by_qid.get(qid, []) or []),
                "opinions": opinions,
            })
            conclusion = narrative_row.get("conclusion")
            if conclusion:
                conclusions.append({"query": query, "text": conclusion,
                                    "entry_ids": list(narrative_row.get("entry_ids", []) or []),
                                    "source": conclusion_source})
            for item in narrative_row.get("key_findings", []) or []:
                if isinstance(item, dict):
                    text = item.get("text", "")
                    entry_ids = item.get("entry_ids", [])
                    src = item.get("source") or row_source
                else:
                    text = item
                    entry_ids = narrative_row.get("entry_ids", [])
                    src = row_source
                if text:
                    findings.append({"query": query, "text": text,
                                     "entry_ids": list(entry_ids or []), "source": src})
            dims: Dict[str, Any] = {}
            for key in ("trends", "comparisons", "causes", "impacts", "problems",
                        "opportunities"):
                values = narrative_row.get(key, [])
                items: List[Dict[str, Any]] = []
                for value in values if isinstance(values, list) else []:
                    if isinstance(value, dict):
                        text = _guard_text(value.get("text"), "point", [])
                        if text is None and value.get("text"):
                            text = str(value.get("text"))
                        if text:
                            copy = dict(value)
                            copy["text"] = text
                            copy.setdefault("entry_ids", [])
                            copy.setdefault("source", row_source)
                            items.append(copy)
                    elif str(value or "").strip():
                        items.append({"text": str(value)[: _CAPS["point"]],
                                      "entry_ids": [], "source": row_source})
                dims[key] = items
            insights.append({"query": query, **dims})

        # ---- scope & methodology ----
        sources = sorted({str(e.get("domain") or "").strip() for e in entries
                          if str(e.get("domain") or "").strip()})
        source_map: Dict[str, Dict[str, Any]] = {}
        source_tier_counts: Dict[str, int] = {}
        for entry in entries:
            domain = str(entry.get("domain") or "").strip()
            tier = _entry_tier(entry)
            source_tier_counts[tier] = source_tier_counts.get(tier, 0) + 1
            if not domain:
                continue
            row = source_map.get(domain)
            if row is None:
                row = {"domain": domain, "tier": tier, "tier_rank": _tier_rank(tier),
                       "entry_count": 0, "entry_ids": []}
                source_map[domain] = row
            row["entry_count"] += 1
            eid = _as_int(entry.get("id"), None)
            if eid is not None:
                row["entry_ids"].append(eid)
        source_details = sorted(source_map.values(),
                                key=lambda r: (r["tier_rank"], r["domain"]))
        # publication span (legacy time_range 别名；全量有效才 available)
        total_entries = len(entries)
        pub_values = [_published_raw(e) for e in entries]
        parsed_pub: List[Tuple[datetime, str]] = []
        covered_pub = 0
        time_issue = ""
        for stamp in pub_values:
            parsed = _parse_dt(stamp)
            if parsed is not None:
                covered_pub += 1
                parsed_pub.append((parsed, stamp))
        if total_entries == 0:
            time_issue = ""
        elif covered_pub < total_entries:
            time_issue = ("部分条目发布日期缺失或格式无效，时间范围未提供完整跨度（发布跨度不可用）。"
                          if covered_pub else "条目发布时间未提供或格式无效，时间范围未提供（发布跨度不可用）。")
        else:
            awareness = {value.utcoffset() is not None for value, _ in parsed_pub}
            if len(awareness) != 1:
                time_issue = "条目时间时区口径不一致，时间范围未提供（发布跨度不可用）。"
        pub_available = bool(total_entries) and covered_pub == total_entries and not time_issue
        if pub_available:
            start = min(parsed_pub, key=lambda pair: pair[0])[1]
            end = max(parsed_pub, key=lambda pair: pair[0])[1]
        else:
            start = end = "未提供"
        publication_span = {"start": start, "end": end, "basis": "published_at",
                            "available": pub_available, "covered": covered_pub,
                            "total": total_entries}
        time_range = {"start": start, "end": end}
        # discovery span
        seen_values: List[str] = []
        new_this_scan = 0
        for entry in entries:
            if bool(entry.get("is_new_this_scan", True)):
                new_this_scan += 1
            stamp = _first_seen_raw(entry)
            if stamp:
                seen_values.append(stamp)
        parsed_seen: List[Tuple[datetime, str]] = []
        for stamp in seen_values:
            parsed = _parse_dt(stamp)
            if parsed is not None:
                parsed_seen.append((parsed, stamp))
        seen_available = bool(parsed_seen) and len(parsed_seen) == len(seen_values)
        if seen_available:
            awareness = {value.utcoffset() is not None for value, _ in parsed_seen}
            if len(awareness) != 1:
                seen_available = False
        if seen_available:
            d_start = min(parsed_seen, key=lambda pair: pair[0])[1]
            d_end = max(parsed_seen, key=lambda pair: pair[0])[1]
        else:
            d_start = d_end = "未提供"
        discovery_span = {"start": d_start, "end": d_end, "basis": "first_seen_at",
                          "available": bool(seen_available), "new_this_scan": new_this_scan}
        # freshness
        as_of_date = _date_part(as_of)
        freshness = {"as_of": str(as_of or "")[:10], "within_7d": 0, "within_30d": 0,
                     "older_30d": 0, "unknown": 0}
        for stamp in pub_values:
            pub_date = _date_part(stamp)
            if pub_date is None or as_of_date is None:
                freshness["unknown"] += 1
                continue
            days = (as_of_date - pub_date).days
            if days <= _FRESH_7D:
                freshness["within_7d"] += 1
                freshness["within_30d"] += 1
            elif days <= _FRESH_30D:
                freshness["within_30d"] += 1
            else:
                freshness["older_30d"] += 1
        risk = counts.get("risk") if isinstance(counts.get("risk"), dict) else {}
        deep_global = counts.get("deep") if isinstance(counts.get("deep"), dict) else _deep_counts(entries)
        limitations = [
            "样本范围仅为本轮巡检发现并纳入统计的候选，不代表总体信息分布。",
            "风险分级描述话题级传播风险，不判定内容真伪。",
        ]
        if not sources:
            limitations.append("来源域名未提供，无法据此比较来源覆盖。")
            data_gaps_out.append("来源域名为空，无法比较来源覆盖。")
        if not entries:
            limitations.append("本轮无候选条目，来源、发布跨度与首次收录时间未提供。")
            data_gaps_out.append("本轮无候选条目，时间与来源范围未提供。")
        elif time_issue:
            limitations.append(time_issue)
            data_gaps_out.append(time_issue)
        if entries and time_issue:
            limitations.append("发布日期与首次收录时间口径不同，不能把发布跨度当作本轮新增发布时间。")
        if entries and not seen_available:
            limitations.append("部分条目缺少有效的首次收录时间，本轮首次收录跨度仅作参考。")
            data_gaps_out.append("部分条目缺少有效的首次收录时间，首次收录跨度不完整。")
        sample_scope = {
            "candidate_rows": len(entries),
            "verified": counts.get("verified", 0),
            "deduped": counts.get("deduped", 0),
            "degraded": counts.get("degraded", 0),
            "candidate_hits": counts.get("candidate_hits", 0),
            "new_candidates": counts.get("new_candidates", counts.get("candidates", 0)),
            "existing_url_hits": counts.get("existing_url_hits", 0),
        }
        coverage = (data_quality or {}).get("coverage") if isinstance(data_quality, dict) else None
        if not isinstance(coverage, dict):
            coverage = {"candidates": counts.get("candidates", 0),
                        "deep_triggered": deep_global.get("triggered", 0),
                        "deep_executed": deep_global.get("executed", 0),
                        "deep_completed": deep_global.get("completed", 0),
                        "deep_degraded": deep_global.get("degraded", 0),
                        "deep_failed": deep_global.get("failed", 0),
                        "not_triggered": deep_global.get("not_triggered", 0)}
        deep_summary = dict(deep_global)
        deep_summary["text"] = _deep_text(deep_global)
        deep_summary["coverage"] = dict(coverage)
        return {
            "basic_info": {"title": title, "scan_id": scan_id, "as_of": as_of,
                           "scan_status": scan_status, "topics": query_names},
            "executive_summary": {"summary": summary,
                                  "core_conclusions": conclusions,
                                  "key_findings": findings,
                                  "main_recommendations": list(followups),
                                  "fallback_summary": _fallback_summary(counts),
                                  "narrative_source": narrative_source},
            "scope_methodology": {
                "sources": sources or ["未提供"],
                "source_details": source_details,
                "source_tier_counts": source_tier_counts,
                "time_range": time_range,
                "publication_span": publication_span,
                "discovery_span": discovery_span,
                "freshness": freshness,
                "business_scope": query_names or ["未提供"],
                "sample_scope": sample_scope,
                "indicator_definitions": {
                    "E": "话题热度代理估计值（话题级）；不是单条文章热度，也不是事实可信度或概率。",
                    "risk_level": "话题级传播风险：由代码按热度、变化、来源广度及可用深查信息分级。",
                    "verified": "深查执行数：本轮产出核查结论标签的数量（含降级/超时带标签），等于 counts.deep.executed。",
                    "with_claim": "有效核查数：深查无降级完成且给出四档风险结论的数量（counts.deep.with_claim）。",
                    "candidate_hits": "本轮命中数：批内 URL 去重与标题指纹去重后进入本轮统计的候选数（含跨轮已见 URL）。",
                    "new_candidates": "本轮新增落库数：命中中首次写入 feed_entries 的候选数（旧 counts.candidates）。",
                    "existing_url_hits": "跨轮 URL 已见数：命中中 URL 已在库的数量（旧 counts.deduped）。",
                    "degraded_events": "降级事件数：各阶段降级/失败事件累计（非条目数、非告警行数），按 data_quality.by_stage 分阶段对账。",
                },
                "statistics_scope": (
                    "候选命中 = 新增落库 + 跨轮 URL 已见；批内 URL 重复与标题指纹合并单独计数"
                    "（batch_url_deduped/fingerprint_deduped），不计入命中。E 为话题级热度代理；"
                    "risk 为话题级传播风险；深查执行含降级/超时带标签，有效核查仅计无降级完成且有主张的结论。"),
            },
            "core_information": {"topics": topic_rows,
                                 "changes": dict(changes),
                                 "comparison": dict(comparison),
                                 "events": list(events_all),
                                 "fact_opinion_note": "facts 为来源条目所述/记录，非独立核验；opinions 为分析性观点。"},
            "insights": {"topics": insights},
            "risks_limitations": {
                "risk_distribution": risk,
                "data_gaps": data_gaps_out,
                "notices": list(notices),
                "deep_summary": deep_summary,
                "sample_bias": limitations[0],
                "scope_limitations": limitations,
                "uncertainty": "来源与样本覆盖受本轮监控词、可用来源、授权及降级状态影响。",
                "followups": list(followups),
                "narrative": dict(narrative or {}),
                "data_quality": dict(data_quality or {}),
            },
        }

    # ---- (2) 叙述：LLM 一次调用（解析失败同 deadline 内最多重试 max_parse_retries 次） ----

    def _narrate(self, *, entries: List[Dict[str, Any]], queries: List[Dict[str, Any]],
                 counts: Dict[str, Any], topic_stats: List[Dict[str, Any]],
                 growth_by_qid: Dict[str, float],
                 cancel_check: Optional[Callable[[], bool]],
                 errors: List[Dict[str, str]],
                 gaps: List[str],
                 meta: Optional[Dict[str, Any]] = None) -> Tuple[str, Dict[str, Any]]:
        """LLM 叙述（预算 rules["max_llm_calls"]；解析失败最多重试 1 次）。

        返回 (llm_status, 清洗后的字段 dict)；任何不调用/调用失败的出口都记
        error + narrative 元数据 + legacy gaps 原因，title/summary/topic_reports
        由代码兜底。
        """
        meta = meta if isinstance(meta, dict) else {}
        meta.update({"attempts": 0, "reason_code": "", "reason_text": ""})

        def finish(status: str, fields: Dict[str, Any], code: str, text: str,
                   gap: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
            meta.update({"reason_code": code, "reason_text": text})
            if status != "ok":
                gaps.append(gap if gap is not None else f"本轮未生成叙述性报告：{text}")
            return status, fields

        if not self.rules["enabled"]:
            return finish("disabled", {}, "disabled", "报告功能未启用（report.enabled=false）")
        if not entries:
            return finish("skipped_empty", {}, "skipped_empty", "本轮没有候选条目",
                          gap="本轮没有候选条目，未生成叙述性报告")
        if _cancelled(cancel_check):
            return finish("cancelled", {}, "cancelled", "生成前已取消")
        if int(self.rules["max_llm_calls"]) < 1:
            # 夹取保证 ≥1，这里是双保险：预算为零等价于"不调用"
            errors.append({"stage": "report", "category": "llm_budget",
                           "detail": "模型调用预算不足，未发起调用"})
            return finish("budget_exhausted", {}, "llm_budget", "模型调用预算已用尽")

        system = self._system_prompt()
        base_user = self._user_text(entries, queries, counts, topic_stats, growth_by_qid)
        retries = int(self.rules.get("max_parse_retries", 1) or 0)
        max_attempts = 1 + max(0, retries)
        started = time.monotonic()
        deadline_s = float(self.rules.get("deadline_s") or 0)
        attempt = 0
        last_code, last_text, last_status = "llm_unavailable", "模型不可用", "unavailable"
        last_gap: Optional[str] = None
        while attempt < max_attempts:
            attempt += 1
            meta["attempts"] = attempt
            user = base_user if attempt == 1 else (base_user + "\n\n" + _RETRY_HINT)
            try:
                result = self.llm_fn(system, user)
            except Exception as exc:  # noqa: BLE001  模型侧异常按 error 记，不外抛
                errors.append({"stage": "report", "category": "llm_exception",
                               "detail": f"模型调用抛异常：{type(exc).__name__}: {exc}"})
                return finish("error", {}, "llm_exception", "模型调用异常")
            obj, err = _unpack_llm(result)
            retryable = False
            if err:
                code, text, category, status = _classify_llm_error(err)
                if code == "llm_budget":
                    errors.append({"stage": "report", "category": "llm_budget",
                                   "detail": f"模型返回预算耗尽：{err}"})
                    return finish("budget_exhausted", {}, code, text)
                if category == "llm_bad_output":
                    # 模型有响应，只是正文无法解析：不是"模型不可用"，如实记为输出失败。
                    retryable = True
                    errors.append({"stage": "report", "category": "llm_bad_output",
                                   "detail": f"模型输出无法解析：{err}"})
                    last_gap = "本轮未生成叙述性报告：模型输出无法解析"
                elif category == "llm_bad_shape":
                    # 返回形状不符（裸非 dict / llm_bad_shape:*）：按 mainline 记 unavailable，
                    # 不重试、不误归为"模型不可用"之外的输出解析失败。
                    errors.append({"stage": "report", "category": "llm_bad_shape",
                                   "detail": f"模型返回不是 JSON 对象（{err}，"
                                             f"第 {attempt} 次尝试）"})
                    last_gap = "本轮未生成叙述性报告：模型返回形状不符"
                else:
                    errors.append({"stage": "report", "category": category,
                                   "detail": f"模型不可用：{err}"})
                    last_gap = "本轮未生成叙述性报告：模型不可用"
                last_code, last_text, last_status = code, text, status
            elif not isinstance(obj, dict):
                errors.append({"stage": "report", "category": "llm_bad_shape",
                               "detail": f"模型返回不是 JSON 对象（{type(obj).__name__}，第 {attempt} 次尝试）"})
                last_code, last_text, last_status = "llm_parse_error", "模型返回无法解析的 JSON", "unavailable"
                last_gap = "本轮未生成叙述性报告：模型返回形状不符"
                retryable = False
            elif not any(key in obj for key in _LLM_KEYS):
                errors.append({"stage": "report", "category": "llm_no_keys",
                               "detail": "模型返回缺少全部关键键（title/summary/"
                                         "topic_notes/analysis/risks/followups/topic_reports，"
                                         f"第 {attempt} 次尝试）"})
                last_code, last_text, last_status = "llm_unavailable", "模型返回缺少关键字段", "unavailable"
                last_gap = "本轮未生成叙述性报告：模型返回缺少关键字段"
            else:
                fields = self._validate_llm_fields(obj, entries=entries, queries=queries,
                                                   errors=errors)
                meta.update({"reason_code": "ok", "reason_text": "模型叙述已生成"})
                return "ok", fields
            # -- 失败路径：仅在解析类失败、未超次数且同 deadline 内重试 --
            if attempt < max_attempts and retryable:
                if deadline_s > 0 and (time.monotonic() - started) >= deadline_s:
                    break
                if _cancelled(cancel_check):
                    break
                continue
            break
        return finish(last_status, {}, last_code, last_text, gap=last_gap)

    def _default_llm_fn(self, system: str,
                        user: str) -> Tuple[Optional[Dict[str, Any]], str]:
        """缺省 llm_fn（写法参照 platform/domains.py）：chat_json 适配成 (obj, err)。

        temperature=0、max_tokens=rules["max_tokens"]、extra_params={}（显式空 dict
        关闭 reasoning，避免推理占满输出预算）、namespace="platform_report"；
        import 失败（未装依赖/模块被摘）/调用异常都不抛，返回 (None, err)。
        """
        try:
            from mylocalai.llm.llm_client import chat_json
            obj, err = chat_json(system, user, temperature=0,
                                 max_tokens=int(self.rules["max_tokens"]),
                                 extra_params={},
                                 namespace="platform_report")
        except Exception as exc:  # noqa: BLE001  import 失败/调用异常都不抛
            return None, str(exc)
        if obj is None:
            return None, (err or "模型未返回可用 JSON")
        return obj, (err or "")

    @staticmethod
    def _system_prompt() -> str:
        """system = SKILL.md 原文 + 机器契约（文件缺失用精简兜底，不让运行崩）。"""
        try:
            text = _SKILL_PATH.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001  指令文件缺失 = 指令变短，不是运行失败
            text = _SKILL_FALLBACK
        return (text.strip() + "\n\n" + _MACHINE_CONTRACT).strip()

    def _user_text(self, entries: List[Dict[str, Any]], queries: List[Dict[str, Any]],
                   counts: Dict[str, Any], topic_stats: List[Dict[str, Any]],
                   growth_by_qid: Dict[str, float]) -> str:
        """user 文本 = 监控词清单 + counts 摘要 + 条目清单（契约冻结的三段）。

        条目 ≤ max_entries 条、每条 ≤ max_chars_per_entry 字；超出部分明说
        "仅展示前 N 条"——不让模型以为看到了全部。
        """
        max_entries = int(self.rules["max_entries"])
        max_chars = int(self.rules["max_chars_per_entry"])
        lines: List[str] = ["监控词清单："]
        for idx, stat in enumerate(topic_stats, 1):
            query = queries[idx - 1] if idx - 1 < len(queries) else {}
            domain = str(query.get("domain") or "").strip() if isinstance(query, dict) else ""
            e_txt = "暂无" if stat.get("e") is None else f"{stat['e']:g}"
            state = str(stat.get("growth_state") or "unknown")
            if state == "no_baseline":
                growth_txt = "暂无基准"
            elif state == "unknown":
                growth_txt = "未知"
            else:
                growth_txt = f"{stat.get('growth'):g}%" if stat.get("growth") is not None else "未知"
            lines.append(f"{idx}. {stat['query']}｜话题热度代理（话题级）E={e_txt}｜环比={growth_txt}"
                         f"｜命中 {stat.get('hits', 0)} 条（新增 {stat.get('candidates', 0)} 条、"
                         f"跨轮 URL 已见 {stat.get('existing_url_hits', 0)} 条）"
                         f"｜领域：{domain or '未判定'}")
        risk = counts["risk"]
        deep = counts.get("deep") or {}
        lines.append("")
        lines.append(f"计数：话题 {counts['queries']}｜候选命中 {counts.get('candidate_hits', 0)} 条"
                     f"（新增 {counts.get('new_candidates', counts['candidates'])} 条、"
                     f"跨轮 URL 已见 {counts.get('existing_url_hits', 0)} 条）"
                     f"｜深查执行 {counts['verified']}（完成 {deep.get('completed', 0)}、"
                     f"降级 {deep.get('degraded', 0)}）｜有效核查 {deep.get('with_claim', 0)}"
                     f"｜降级事件 {counts['degraded']}｜风险分布：关注 {risk['notice']}、"
                     f"疑似 {risk['suspect']}、高危 {risk['high']}、紧急 {risk['urgent']}")
        lines.append("")
        lines.append("分话题条目清单（只允许在所属话题内归纳；不同话题不得合并）：")
        by_qid: Dict[str, List[Dict[str, Any]]] = {}
        for entry in entries:
            by_qid.setdefault(_qkey(entry.get("query_id")), []).append(entry)
        shown = 0
        for query in queries:
            qid = _qkey(query.get("id"))
            group = by_qid.get(qid, [])
            if not group:
                continue
            query_name = str(query.get("query") or "").strip() or "（未命名监控词）"
            lines.append(f"【话题：{query_name}】")
            for idx, entry in enumerate(group, 1):
                if shown >= max_entries:
                    break
                lines.append(_entry_line(_entry_tag(entry, idx), entry,
                                         _entry_growth(entry, growth_by_qid), max_chars))
                shown += 1
            if shown >= max_entries:
                break
        if len(entries) > shown:
            lines.append(f"（仅展示前 {shown} 条，共 {len(entries)} 条；未展示条目不得推断）")
        return "\n".join(lines)

    # ---- (3) 代码校验：安全闸 + 截断 + 白名单 ----

    def _validate_llm_fields(self, obj: Dict[str, Any], *, entries: List[Dict[str, Any]],
                             queries: List[Dict[str, Any]],
                             errors: List[Dict[str, str]]) -> Dict[str, Any]:
        """校验 LLM 输出：白名单（query 集合 / entry_id 集合）+ 安全闸 + 截断。"""
        whitelist = {e["id"] for e in entries
                     if isinstance(e.get("id"), int) and not isinstance(e.get("id"), bool)}
        query_texts = {str(q.get("query") or "").strip() for q in queries}
        query_texts.discard("")
        return {
            "title": _guard_text(obj.get("title"), "title", errors),
            "summary": _guard_text(obj.get("summary"), "summary", errors),
            "risks": _guard_text(obj.get("risks"), "risks", errors) or "",
            "topic_notes": self._clean_topic_notes(obj.get("topic_notes"),
                                                   query_texts, errors),
            "analysis": self._clean_analysis(obj.get("analysis"), whitelist, errors),
            "followups": self._clean_followups(obj.get("followups"), errors),
            "topic_reports": self._clean_topic_reports(
                obj.get("topic_reports"), queries, entries, errors),
        }

    @staticmethod
    def _clean_topic_reports(raw: Any, queries: List[Dict[str, Any]],
                             entries: List[Dict[str, Any]],
                             errors: List[Dict[str, str]]) -> List[Dict[str, Any]]:
        """Validate per-topic narrative and enforce query-local entry references."""
        rows = _as_rows(raw, "topic_reports", errors)
        query_ids = {str(q.get("query") or "").strip(): _qkey(q.get("id"))
                     for q in queries if str(q.get("query") or "").strip()}
        ids_by_query: Dict[str, set] = {}
        for entry in entries:
            entry_id = _as_int(entry.get("id"), None)
            if entry_id is None:
                continue
            query = next((name for name, qid in query_ids.items()
                          if qid == _qkey(entry.get("query_id"))), None)
            if query:
                ids_by_query.setdefault(query, set()).add(entry_id)
        text_fields = ("key_findings", "opinions", "trends", "comparisons",
                       "causes", "impacts", "problems", "opportunities")
        out = []
        seen = set()
        for row in rows:
            query = str(row.get("query") or "").strip()
            if query not in query_ids:
                errors.append({"stage": "report", "category": "unknown_query",
                               "detail": "topic_report 的 query 不在本轮清单内，整组丢弃"})
                continue
            if query in seen:
                errors.append({"stage": "report", "category": "duplicate_topic",
                               "detail": "topic_report 有重复话题，后续重复组已丢弃"})
                continue
            seen.add(query)
            local_ids = ids_by_query.get(query, set())
            cleaned: Dict[str, Any] = {"query": query, "source": "llm"}
            conclusion = _guard_text(row.get("conclusion"), "point", errors)
            cleaned["conclusion"] = conclusion or ""
            for field in text_fields:
                values = row.get(field)
                if values is None:
                    cleaned[field] = []
                    continue
                if not isinstance(values, list):
                    errors.append({"stage": "report", "category": "bad_llm_field",
                                   "detail": f"topic_reports.{field} 不是数组，已按空处理"})
                    cleaned[field] = []
                    continue
                items = []
                for value in values[:_HIGHLIGHTS]:
                    if isinstance(value, dict):
                        text = _guard_text(value.get("text"), "point", errors)
                        ids = _filter_entry_ids(value.get("entry_ids"), local_ids, errors)
                    else:
                        text = _guard_text(value, "point", errors)
                        ids = []
                    if text:
                        items.append({"text": text, "entry_ids": ids, "source": "llm"})
                cleaned[field] = items
            cleaned["entry_ids"] = _filter_entry_ids(row.get("entry_ids"), local_ids, errors)
            out.append(cleaned)
        return out

    @staticmethod
    def _clean_topic_notes(raw: Any, query_texts: set,
                           errors: List[Dict[str, str]]) -> List[Dict[str, str]]:
        """topic_notes：query 必须在本轮监控词清单内（否则整条丢弃记 error）；
        note 过安全闸 + 截断到 300 字。"""
        out: List[Dict[str, Any]] = []
        for row in _as_rows(raw, "topic_notes", errors):
            query = str(row.get("query") or "").strip()
            if query not in query_texts:
                errors.append({"stage": "report", "category": "unknown_query",
                               "detail": "topic_note 的 query 不在本轮监控词清单内，"
                                         f"整条丢弃：{query or '（空）'}"})
                continue
            note = _guard_text(row.get("note"), "note", errors)
            if note is None:
                continue
            out.append({"query": query, "note": note, "source": "llm"})
        return out

    @staticmethod
    def _clean_analysis(raw: Any, whitelist: set,
                        errors: List[Dict[str, str]]) -> List[Dict[str, Any]]:
        """analysis：point 过安全闸 + 截断到 400 字；entry_ids 按白名单收敛。"""
        out: List[Dict[str, Any]] = []
        for row in _as_rows(raw, "analysis", errors):
            point = _guard_text(row.get("point"), "point", errors)
            if point is None:
                continue
            out.append({"point": point,
                        "entry_ids": _filter_entry_ids(row.get("entry_ids"),
                                                       whitelist, errors),
                        "source": "llm"})
        return out

    @staticmethod
    def _clean_followups(raw: Any, errors: List[Dict[str, str]]) -> List[str]:
        """followups：至多 5 条，每条过安全闸 + 截断到 120 字。"""
        if raw is None:
            return []
        if not isinstance(raw, list):
            errors.append({"stage": "report", "category": "bad_llm_field",
                           "detail": "followups 不是数组，已按空处理"})
            return []
        out: List[str] = []
        for item in raw[:_FOLLOWUPS]:
            text = _guard_text(item, "followup", errors)
            if text is not None:
                out.append(text)
        return out

    # ---- 内部小助手 ----

    def _now(self) -> str:
        """当前时间（时钟不可用/抛异常时退系统默认，绝不外抛）。"""
        if not callable(self.clock):
            return _default_clock()
        try:
            return str(self.clock())
        except Exception:  # noqa: BLE001  时钟坏了不该让报告崩
            return _default_clock()


def _default_reason_code(status: str) -> str:
    return {"ok": "ok", "disabled": "disabled", "skipped_empty": "skipped_empty",
            "cancelled": "cancelled", "budget_exhausted": "llm_budget",
            "error": "llm_exception"}.get(status, "llm_unavailable")


def _default_reason_text(status: str) -> str:
    return {"ok": "模型叙述已生成", "disabled": "报告功能未启用（report.enabled=false）",
            "skipped_empty": "本轮没有候选条目", "cancelled": "生成前已取消",
            "budget_exhausted": "模型调用预算已用尽", "error": "模型调用异常"}.get(
                status, "模型不可用")


def _entry_tag(entry: Dict[str, Any], idx: int) -> str:
    """条目引用标签：有落库 id → E{id}；无 id → 序号占位并明标"未落库"
    （它不进 analysis 白名单——模型引用它会被代码移除并记 error）。"""
    entry_id = _as_int(entry.get("id"), None)
    return f"E{entry_id}" if entry_id is not None else f"E{idx}(未落库)"


def _entry_growth(entry: Dict[str, Any], growth_by_qid: Dict[str, float]) -> float:
    """条目环比：优先所属监控词的 growth；查不到再用条目自己的 e/e_prev 现算。"""
    key = _qkey(entry.get("query_id"))
    if key in growth_by_qid:
        return growth_by_qid[key]
    return _growth_percent(_as_float(entry.get("e_score")), _as_float(entry.get("e_prev")))


def _entry_line(tag: str, entry: Dict[str, Any], growth: float, limit: int) -> str:
    """单条目行（契约冻结格式，超长截到 limit）：

    [E{id}] {risk_label}｜《{title}》｜{domain}｜E={e}｜环比={growth}%｜
    深查：{verdict_label}({risk_score})｜领域：{topic_domain}｜摘要：{原文 snippet}
    """
    level = _risk_level_or_notice(entry.get("risk_level"))
    label = _risk_labels().get(level, level)
    title = str(entry.get("title") or "").strip() or "（无标题）"
    domain = str(entry.get("domain") or "").strip() or "未知域名"
    e = _as_float(entry.get("e_score"))
    e_txt = "暂无" if e is None else f"{e:g}"
    verdict = str(entry.get("verdict_label") or "").strip()
    score = _as_float(entry.get("risk_score"))
    if verdict:
        deep = (f"深查：{verdict}({score:g})" if score is not None
                else f"深查：{verdict}(无风险分)")
    else:
        deep = "深查：未深查"
    topic = str(entry.get("topic_domain") or "").strip() or "未判定"
    tier = _entry_tier(entry)
    line = (f"[{tag}] {label}｜《{title}》｜{domain}（{tier}）｜E={e_txt}｜环比={growth:g}%"
            f"｜{deep}｜领域：{topic}")
    snippet = _entry_snippet(entry)
    if snippet:
        line += f"｜摘要：{snippet}"
    return line[:limit]
