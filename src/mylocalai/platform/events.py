# -*- coding: utf-8 -*-
"""确定性事件聚类（platform/events.py）：把同一话题的条目聚成事件卡，并识别资料/聚合页。

契约：`.tmp/p0p1-contract.md` §6（W7）。纯函数：无 IO、无 LLM、无网络、不读时钟/随机数；
同样的输入必得同样的输出，且与输入列表顺序无关（排序键全是显式 id / 时间 / tier / 域名）。
条目永不因聚类被丢弃：全部文章仍在 facts 里，事件只是"这些文章在讲同一件事"的视图。

规则（method="rule_v1"）：
  1. **资料/聚合页排除**（不进事件，单列 ``pages``）：
     - URL path 含 ``/subject/`` → ``topic_hub``；
     - 标题归一化后等于 query，或含"最新相关消息"/"最新消息"/"相关消息" → ``aggregator``；
     - 摘要为空/仅日期串，且标题极短（归一化后 ≤8 字）→ ``topic_hub``。
  2. **事件阶段**：pre（将于|举行|投票日|倒计时|投票前|迎来）→ post（结果|计票|赢得|选后|
     之后|后的|公投|角力|共识|重组|版图|评论）→ other；pre 优先于 post。
  3. **聚类**（仅非页面条目）：同阶段 + 同一年 + 日期差 ≤ ``window_days`` +（标题 2-gram
     交集 ≥2 或 ``title_similarity`` ≥ ``threshold``）。``discovered_at`` 缺失/不可解析的
     条目**只按指纹**（``title_similarity`` ≥ threshold）聚：可挂靠到已有簇，但一次只挂靠
     一个簇（不桥接两个簇），因此任何事件都不会跨年。
  4. **事件卡**：见 ``_build_event``；成员 ``entry_ids`` 按发布时间（``discovered_at``）升序。
"""

from __future__ import annotations

import math
import re
import unicodedata
from datetime import date
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from mylocalai.dossier.store import title_similarity
from mylocalai.retrieval.sources import classify_domain, normalize_host, tier_rank

__all__ = ["cluster_events", "EVENT_METHOD"]

#: 规则版本号（事件卡 method 字段）。
EVENT_METHOD = "rule_v1"

_DEFAULT_WINDOW_DAYS = 30
_DEFAULT_THRESHOLD = 0.72
#: 标题极短阈值（归一化后的字符数，含边界）。
_SHORT_TITLE_CHARS = 8
#: 标题 2-gram 交集阈值（至少共享 2 个二元组才算同一事件线索）。
_MIN_BIGRAM_OVERLAP = 2

#: 阶段锚点词（契约原文；在归一化标题上匹配）。pre 优先于 post。
_PRE_RE = re.compile(r"将于|举行|投票日|倒计时|投票前|迎来")
_POST_RE = re.compile(r"结果|计票|赢得|选后|之后|后的|公投|角力|共识|重组|版图|评论")

#: 泛标题标记（聚合页/"最新消息"列表页的确定性信号）。
_GENERIC_TITLE_MARKERS = ("最新相关消息", "最新消息", "相关消息")

#: 仅日期摘要识别：先剥日期/时间片段，剩余无字母数字即视为"仅日期"。
_DATE_TIME_PATTERNS = (
    re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日"),
    re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月"),
    re.compile(r"\d{4}\s*[-/.]\s*\d{1,2}\s*[-/.]\s*\d{1,2}"),
    re.compile(r"\d{1,2}\s*月\s*\d{1,2}\s*日"),
    re.compile(r"\d{1,2}:\d{2}(?::\d{2})?"),
)

#: 风险档从低到高（与 report pipeline 的 _RISK_LEVELS 同序）；未知档不计入"最高档"。
_RISK_ORDER = {"notice": 0, "suspect": 1, "high": 2, "urgent": 3}

#: 内部记录类型（dict 即可；仅本模块消费）。
_Record = Dict[str, Any]
#: 排序键：(0, int_id, "") 或 (1, 0, str_id)，保证 int/str 混合 id 也能稳定比较。
_IdKey = Tuple[int, int, str]


# ---------------------------------------------------------------------------
# 归一化与基础判定（纯函数）
# ---------------------------------------------------------------------------

def _norm(text: Any) -> str:
    """NFKC → 小写 → 仅保留字母数字（中文保留）；坏输入按空串。"""
    try:
        s = unicodedata.normalize("NFKC", str(text or ""))
    except Exception:  # noqa: BLE001  归一化是增益层，任何意外按空串
        return ""
    return "".join(ch for ch in s.lower() if ch.isalnum())


def _id_key(value: Any) -> _IdKey:
    """id 的稳定排序键（int 优先按数值，其余按字符串；不抛）。"""
    if isinstance(value, bool):
        return (1, 0, str(value))
    if isinstance(value, int):
        return (0, value, "")
    text = str(value)
    try:
        return (0, int(text), "")
    except (TypeError, ValueError):
        return (1, 0, text)


def _title_bigrams(title: Any) -> FrozenSet[str]:
    """归一化标题的字符 2-gram 集合（不足 2 字为空集）。"""
    s = _norm(title)
    if len(s) < _MIN_BIGRAM_OVERLAP:
        return frozenset()
    return frozenset(s[i:i + 2] for i in range(len(s) - 1))


def _event_stage(title: Any) -> str:
    """事件阶段：pre（选前）→ post（结果/选后）→ other；pre 优先。"""
    s = _norm(title)
    if _PRE_RE.search(s):
        return "pre"
    if _POST_RE.search(s):
        return "post"
    return "other"


def _is_empty_or_date_only(snippet: Any) -> bool:
    """摘要为空、纯空白，或去掉日期/时间片段后不剩任何字母数字（如 "2026年10月23日 -"）。"""
    try:
        s = unicodedata.normalize("NFKC", str(snippet or "")).strip()
    except Exception:  # noqa: BLE001
        return True
    if not s:
        return True
    for pattern in _DATE_TIME_PATTERNS:
        s = pattern.sub(" ", s)
    return not any(ch.isalnum() for ch in s)


def _page_kind(rec: _Record, query_norm: str) -> str:
    """资料/聚合页判定；不是页面返回空串。优先级：/subject/ → 泛标题/等于 query → 短标题+空摘要。"""
    url = rec["url"]
    try:
        path = urlparse(url).path or ""
    except ValueError:
        path = url
    if "/subject/" in path.lower():
        return "topic_hub"
    title_norm = _norm(rec["title"])
    if query_norm and title_norm == query_norm:
        return "aggregator"
    if any(marker in title_norm for marker in _GENERIC_TITLE_MARKERS):
        return "aggregator"
    if len(title_norm) <= _SHORT_TITLE_CHARS and _is_empty_or_date_only(rec["snippet"]):
        return "topic_hub"
    return ""


def _parse_day(value: Any) -> Optional[date]:
    """取 discovered_at 前 10 位按 YYYY-MM-DD 严格解析；失败返回 None（按"缺失日期"处理）。"""
    head = str(value or "").strip()[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", head):
        return None
    try:
        return date(int(head[0:4]), int(head[5:7]), int(head[8:10]))
    except ValueError:
        return None


def _to_float(value: Any) -> Optional[float]:
    """有限数值→float；bool/非法/NaN/Inf → None。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _sanitize_window(window_days: Any) -> int:
    try:
        if isinstance(window_days, bool):
            raise TypeError
        days = int(window_days)
    except (TypeError, ValueError):
        return _DEFAULT_WINDOW_DAYS
    return max(0, days)


def _sanitize_threshold(threshold: Any) -> float:
    try:
        if isinstance(threshold, bool):
            raise TypeError
        value = float(threshold)
    except (TypeError, ValueError):
        return _DEFAULT_THRESHOLD
    if not math.isfinite(value):
        return _DEFAULT_THRESHOLD
    return max(0.0, value)


# ---------------------------------------------------------------------------
# 内部记录
# ---------------------------------------------------------------------------

def _record(entry: Dict[str, Any]) -> _Record:
    """把 pipeline 的 topic_entry 归一成内部记录（只读，不改输入）。"""
    url = str(entry.get("url") or "").strip()
    title = "" if entry.get("title") is None else str(entry.get("title"))
    snippet = "" if entry.get("snippet") is None else str(entry.get("snippet"))
    domain = str(entry.get("domain") or "").strip().lower()
    if not domain and url:
        domain = normalize_host(url)
    tier = str(entry.get("domain_tier") or "").strip()
    if not tier:
        tier = classify_domain(domain or url)
    raw_day = entry.get("discovered_at")
    return {
        "id": entry.get("id"),
        "title": title,
        "snippet": snippet,
        "url": url,
        "domain": domain,
        "tier": tier,
        "tier_rank": tier_rank(tier),
        "discovered_at": str(raw_day or "").strip(),
        "day": _parse_day(raw_day),
        "stage": _event_stage(title),
        "bigrams": _title_bigrams(title),
        "status": str(entry.get("status") or "").strip(),
        "risk_level": str(entry.get("risk_level") or "").strip(),
        "e_score": entry.get("e_score"),
    }


# ---------------------------------------------------------------------------
# 连接判定
# ---------------------------------------------------------------------------

def _dated_match(a: _Record, b: _Record, window_days: int, threshold: float) -> Tuple[bool, Tuple[str, ...]]:
    """两条都有日期的条目是否连边；返回 (是否连边, 命中的规则名)。

    必须同时满足：同阶段、同一年、日期差 ≤ window_days；然后标题 2-gram 交集 ≥2
    或 title_similarity ≥ threshold 任一命中。
    """
    if a["stage"] != b["stage"]:
        return False, ()
    if a["day"].year != b["day"].year:
        return False, ()
    if abs((a["day"] - b["day"]).days) > window_days:
        return False, ()
    rules: List[str] = []
    if len(a["bigrams"] & b["bigrams"]) >= _MIN_BIGRAM_OVERLAP:
        rules.append("bigram")
    if title_similarity(a["title"], b["title"]) >= threshold:
        rules.append("similarity")
    return bool(rules), tuple(rules)


class _DSU:
    """并查集（单链接）：小下标为根，仅用于确定性分组。"""

    __slots__ = ("parent",)

    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        parent = self.parent
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if ra < rb:
            self.parent[rb] = ra
        else:
            self.parent[ra] = rb


# ---------------------------------------------------------------------------
# 代表条目、来源、事件卡
# ---------------------------------------------------------------------------

def _entry_order(rec: _Record) -> Tuple[int, date, _IdKey]:
    """entry_ids 排序键：discovered_at 升序；缺失日期排最后；同日按 id 升序。"""
    if rec["day"] is None:
        return (1, date.max, _id_key(rec["id"]))
    return (0, rec["day"], _id_key(rec["id"]))


def _representative(members: Sequence[_Record]) -> _Record:
    """代表条目：优先 status=="verified" → tier_rank 小 → snippet 长 → id 小。"""
    def key(rec: _Record) -> Tuple[int, int, int, _IdKey]:
        verified = 0 if rec["status"].lower() == "verified" else 1
        return (verified, rec["tier_rank"], -len(rec["snippet"]), _id_key(rec["id"]))

    return min(members, key=key)


def _cluster_stage(members: Sequence[_Record], rep: _Record) -> str:
    """簇阶段：有日期成员同阶段（连边前提）；纯缺失日期簇取代表条目的阶段。"""
    for rec in sorted(members, key=lambda r: _id_key(r["id"])):
        if rec["day"] is not None:
            return rec["stage"]
    return rep["stage"]


def _highest_risk(members: Sequence[_Record]) -> str:
    """簇内最高风险档（notice<suspect<high<urgent）；未知档不参与，全未知取首个非空值。"""
    ordered = sorted(members, key=lambda r: _id_key(r["id"]))
    best = ""
    best_rank = -1
    for rec in ordered:
        level = rec["risk_level"]
        rank = _RISK_ORDER.get(level.lower(), -1)
        if rank > best_rank:
            best_rank = rank
            best = level
    if best_rank < 0:
        best = next((rec["risk_level"] for rec in ordered if rec["risk_level"]), "")
    return best


def _event_reasons(
    members: Sequence[_Record], rules: FrozenSet[str], stage: str, window_days: int,
    threshold: float,
) -> List[str]:
    """聚类依据（确定性、可解释）：固定顺序输出，便于测试与前端展示。"""
    dated = [rec for rec in members if rec["day"] is not None]
    has_missing = any(rec["day"] is None for rec in members)
    reasons: List[str] = []
    if dated:
        reasons.append(f"stage={stage}")
        reasons.append(f"window_days<={window_days}")
    if "bigram" in rules:
        reasons.append("title_2gram_overlap>=2")
    if "similarity" in rules or "fingerprint" in rules:
        reasons.append(f"title_similarity>={threshold:g}")
    if has_missing:
        reasons.append("missing_date:fingerprint_only")
    if len(members) == 1:
        reasons.append("singleton")
    return reasons


def _build_event(
    event_id: str, members: Sequence[_Record], rules: FrozenSet[str], rep: _Record,
    stage: str, window_days: int, threshold: float,
) -> Dict[str, Any]:
    ordered_members = sorted(members, key=_entry_order)
    dates = sorted(rec["day"] for rec in members if rec["day"] is not None)
    sources = [
        {"domain": rec["domain"], "tier": rec["tier"], "tier_rank": rec["tier_rank"],
         "entry_id": rec["id"]}
        for rec in sorted(members, key=lambda r: (r["tier_rank"], r["domain"], _id_key(r["id"])))
    ]
    domains = {rec["domain"] for rec in members if rec["domain"]}
    scores = [num for num in (_to_float(rec["e_score"]) for rec in members) if num is not None]
    return {
        "event_id": event_id,
        "title": rep["title"],
        "event_stage": stage,
        "time_range": {
            "start": dates[0].isoformat() if dates else "",
            "end": dates[-1].isoformat() if dates else "",
        },
        "entry_ids": [rec["id"] for rec in ordered_members],
        "representative_entry_id": rep["id"],
        "sources": sources,
        "entry_count": len(members),
        "source_count": len(domains) if domains else len(members),
        "risk_level": _highest_risk(members),
        "e_score": max(scores) if scores else 0.0,
        "snippet": rep["snippet"],
        "method": EVENT_METHOD,
        "reasons": _event_reasons(members, rules, stage, window_days, threshold),
    }


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def cluster_events(
    entries: Optional[Iterable[Dict[str, Any]]],
    query: Any,
    *,
    window_days: int = _DEFAULT_WINDOW_DAYS,
    threshold: float = _DEFAULT_THRESHOLD,
) -> Dict[str, Any]:
    """把同一话题的 ``topic_entries`` 聚成确定性事件卡，并单列资料/聚合页。

    Args:
        entries: pipeline 的 topic_entries（dict：id,title,snippet,url,domain,domain_tier,
            discovered_at,risk_level,e_score,status 等；只读）。调用方保证它们属于同一 query。
        query: 监控词（用于"标题归一化等于 query"的聚合页判定），空/None 也不抛。
        window_days: 同事件最大日期差（天，含边界），默认 30；非法值退回 30，负数按 0。
        threshold: 标题指纹相似度阈值（title_similarity ≥ threshold），默认 0.72。

    Returns:
        ``{"events": [事件卡...], "pages": [{"entry_id": id, "page_kind": "aggregator"|"topic_hub"}]}``。
        events 按簇内最小成员 id 升序编号 EV1、EV2…；pages 按 entry_id 升序。
        空输入返回 ``{"events": [], "pages": []}``；不修改输入。
    """
    window = _sanitize_window(window_days)
    thr = _sanitize_threshold(threshold)
    query_norm = _norm(query)

    # 1) 归一并去重（同 id 只取首次出现；缺 id/非 dict 的条目无法被引用，跳过）。
    records: List[_Record] = []
    seen_ids: set = set()
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        entry_id = entry.get("id")
        if entry_id is None or isinstance(entry_id, (dict, list, set)):
            continue
        try:
            if entry_id in seen_ids:
                continue
            seen_ids.add(entry_id)
        except TypeError:
            continue
        records.append(_record(entry))

    # 2) 资料/聚合页单列，不进事件。
    pages: List[Dict[str, Any]] = []
    event_records: List[_Record] = []
    for rec in records:
        kind = _page_kind(rec, query_norm)
        if kind:
            pages.append({"entry_id": rec["id"], "page_kind": kind})
        else:
            event_records.append(rec)
    pages.sort(key=lambda p: _id_key(p["entry_id"]))

    # 3) 有日期条目：单链接聚类（同阶段 + 同年 + 窗口 + 大二元组交集/指纹）。
    dated = sorted((rec for rec in event_records if rec["day"] is not None),
                   key=lambda r: _id_key(r["id"]))
    missing = sorted((rec for rec in event_records if rec["day"] is None),
                     key=lambda r: _id_key(r["id"]))
    dsu = _DSU(len(dated))
    edges: List[Tuple[int, int, Tuple[str, ...]]] = []
    for i in range(len(dated)):
        for j in range(i + 1, len(dated)):
            linked, matched = _dated_match(dated[i], dated[j], window, thr)
            if linked:
                dsu.union(i, j)
                edges.append((i, j, matched))
    grouped: Dict[int, List[int]] = {}
    for idx in range(len(dated)):
        grouped.setdefault(dsu.find(idx), []).append(idx)
    clusters: List[Dict[str, Any]] = []
    for root in sorted(grouped):
        idxs = grouped[root]
        idx_set = set(idxs)
        rules: set = set()
        for i, j, matched in edges:
            if i in idx_set and j in idx_set:
                rules.update(matched)
        clusters.append({"members": [dated[i] for i in idxs], "rules": rules})

    # 4) 缺失日期条目：只按指纹聚——可挂靠到已有簇（取相似度最高者，平手取簇最小 id），
    #    但一次只挂靠一个簇、不合并两个已有簇，因此不会把不同年份的簇桥接成跨年事件。
    for rec in missing:
        candidates: List[Tuple[float, _IdKey, int]] = []
        for ci, cluster in enumerate(clusters):
            members = cluster["members"]
            best_sim = -1.0
            for member in members:
                sim = title_similarity(rec["title"], member["title"])
                if sim > best_sim:
                    best_sim = sim
            if best_sim >= thr:
                min_key = min(_id_key(m["id"]) for m in members)
                candidates.append((best_sim, min_key, ci))
        if candidates:
            candidates.sort(key=lambda item: (-item[0], item[1]))
            target = clusters[candidates[0][2]]
            target["members"].append(rec)
            target["rules"].add("fingerprint")
        else:
            clusters.append({"members": [rec], "rules": set()})

    # 5) 生成事件卡：按簇内最小成员 id 升序编号 EV1、EV2…。
    prepared: List[Tuple[_IdKey, Dict[str, Any], _Record, str]] = []
    for cluster in clusters:
        members = cluster["members"]
        rep = _representative(members)
        stage = _cluster_stage(members, rep)
        min_key = min(_id_key(m["id"]) for m in members)
        prepared.append((min_key, cluster, rep, stage))
    prepared.sort(key=lambda item: item[0])
    events = [
        _build_event(f"EV{index}", cluster["members"], frozenset(cluster["rules"]), rep, stage,
                     window, thr)
        for index, (_, cluster, rep, stage) in enumerate(prepared, 1)
    ]
    return {"events": events, "pages": pages}
