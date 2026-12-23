# -*- coding: utf-8 -*-
"""资料收集的检索规划器：子问题分型 → 选信源 → 造检索词 → 按覆盖分配预算。

只做字符串与目录表运算：不调模型、不联网、不输出任何分数。选哪个站、发什么
检索词、先发给谁，全部由代码按策略表（planner.json）、信源目录（sources.json）
和领域表（taxonomy.json）给出。

为什么要有它（2026-12-12）：此前"一个子问题 = 一条检索词 = 子问题原文"，不选站、
不分型，信源目录里 anchor=true 的锚点站能不能进候选全看搜索引擎排序；补检索轮
只看关键发现条数，而且重放的是同一批检索词。

四个步骤：
  1. 分型 classify_kind：封闭枚举 status/claim/guideline/study/mechanism/general，
     按策略表线索词的命中数取最高（平手按枚举顺序，无线索 → general）；
  2. 领域 match_domains：主题 + 研究问题 + 全部子问题的文本里，领域表 examples 与
     策略表补充词命中领域 id，命中不了返回空；
  3. 选站 select_hosts：只在目录锚点里选，且只取得正分的。记分项：材料类型对口
     （权重最大）、领域对上（每对一个 +1）、官方权威档、地域对口。领域标签不全，
     所以"对不上"只不加分、不扣分。排序：得分最高的排第一；另一类（官方权威 ↔
     权威媒体/辟谣平台）里得分最高的排第二——通报原文和报道/核查是两类材料，各留
     一个名额；其余按得分。没有站得正分 → 用策略表兜底站；兜底站不是目录锚点 →
     丢弃；同一机构（nvidia.com / nvidia.cn / nvidianews.nvidia.com）只留最前的一个；
  4. 造检索词 plan_queries：每个子问题的变体序列见 variant_order（默认
     site(站1) → cue → site(站2) → neutral → site(站3)）。首轮顺序：每个子问题的
     第一个变体 → 模型的中性检索词 → 各子问题剩下的变体广度优先（所有子问题的
     第 k 个排在任何第 k+1 个之前）。总量受 per_question_max_queries ×
     max_sub_questions 与剩余检索预算约束；补检索轮只给 evidence_by_sq 里为 0 的
     子问题发没试过的变体——流水线传的是**已核验**证据数：未核验的噪声页也会产出
     证据，按全部证据数看每个子问题都"覆盖"了，补检索永远不会启动。
     检索后端不按 site: 限定返回结果（site_broken）时不出 site 变体，并退回"子问题
     原文优先、线索词其次"的现状顺序。

预算分配也管读页（pipeline 侧，开规划器时才生效）：候选页按子问题分组，每组排在
最前的一页先读，先保证"每个子问题都读到一页"；首轮给"没搜到目录锚点候选的子问题"
各留一页读页额度（最多 followup_page_reserve 页）——否则首轮就把 max_pages 读满，
补检索永远不会触发。
铁律不变：site: 限定只由本模块按目录锚点生成。用户主题与模型检索词先过
strip_pii + 剥范围操作符，带不进自己的 site:。模型另写的"中性检索词"不归属任何
子问题（不猜），排在各子问题变体之后，只在首轮发出。

降级：策略表缺失/损坏 → 内置默认；目录或领域表缺失 → 没有可选的站 → 不出 site
变体；子问题清洗后为空 → 该子问题不出检索词。最差情况退化为"子问题原文"。

依赖方向：只 import 标准库与 assistant 内部包，不 import web / platform。
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

from mylocalai.assistant.skills.pipeline import strip_pii
from mylocalai.assistant.skills.transport import strip_query_operators

__all__ = [
    "KINDS", "VARIANTS", "DEFAULT_PLANNER_CONFIG", "load_planner_config",
    "load_catalog", "load_taxonomy", "classify_kind", "match_domains",
    "region_prefers_global", "select_hosts", "plan_queries", "plan_overview",
]

_HERE = Path(__file__).resolve().parent
_PLANNER_PATH = _HERE / "planner.json"
_SOURCES_PATH = _HERE.parent / "sources.json"
_TAXONOMY_PATH = _HERE.parent / "taxonomy.json"

#: 子问题分型的封闭枚举（顺序即平手时的优先级）；general 不带线索词，是兜底
KINDS = ("status", "claim", "guideline", "study", "mechanism", "general")
#: 单个子问题的检索变体种类；variant_order 里可以重复出现 site（每次换下一个站）
VARIANTS = ("site", "cue", "neutral")

#: 内置默认策略：与 planner.json 保持一致。planner.json 缺失/损坏时以此兜底。
DEFAULT_PLANNER_CONFIG: Dict[str, Any] = {
    "version": 1,
    # site: 限定最多轮换几个锚点站（与检索层 search_all(domains=...) 的 ≤3 同口径）
    "site_restricted_max_hosts": 3,
    # 首轮给补检索轮预留几页读页额度：每个"没搜到目录锚点候选的子问题"留一页，
    # 最多留这个数（且不超过 max_pages 的一半）。补检索的前提是读页预算还有余，
    # 而首轮默认就会把 max_pages 读满
    "followup_page_reserve": 2,
    # 几个 site 变体"有结果却没有一条落在目标站上"之后判定后端不认 site:。
    # 取 2 是防误判：有的引擎在站内没有命中时会返回不相关结果而不是空结果
    "site_broken_after": 2,
    "variant_order": ["site", "cue", "site", "neutral", "site"],
    "official_tier": "官方权威",
    "scores": {
        # 材料类型对口的权重必须大于其余各项之和：发什么材料的站，比它登记了哪些
        # 领域标签更能说明它答不答得了这类子问题（领域标签是不完整的）
        "material_match": 8,     # 信源的材料类型对得上本类子问题要找的材料
        "domain_match": 1,       # 信源登记的领域里每对上一个本次识别出的领域 +1
        "official_tier": 1,
        "region_match": 1,
    },
    # scope.region 为空按国内处理；非空且不含这些线索才算偏海外
    "domestic_region_cues": ["中国", "国内", "全国", "大陆", "省", "市", "区", "县", "镇"],
    "kinds": {
        "status": {
            "cues": ["官方回应", "回应", "通报", "进展", "最新情况", "处理结果", "处置"],
            "query_cues": ["通报", "回应"],
            "material_types": ["通报", "回应", "权威发布", "处置公示", "公告"],
            "fallback_hosts": ["xinhuanet.com", "people.com.cn"],
        },
        "claim": {
            "cues": ["是否属实", "属实", "真假", "网传", "传闻", "传言", "说法", "谣言"],
            "query_cues": ["辟谣", "核查"],
            "material_types": ["辟谣", "核查"],
            "fallback_hosts": ["piyao.org.cn", "kepuchina.cn"],
        },
        "guideline": {
            "cues": ["标准", "限量", "限值", "规定", "法规", "办法", "条例", "政策",
                      "许可", "合规"],
            "query_cues": ["通知", "办法", "标准"],
            "material_types": ["政策发布", "指南", "公告"],
            "fallback_hosts": ["xinhuanet.com", "people.com.cn"],
        },
        "study": {
            "cues": ["研究", "数据", "调查", "实验", "统计", "论文", "样本", "发生率",
                     "比例"],
            "query_cues": ["研究", "数据", "调查"],
            "material_types": ["科研发布", "数据", "调查", "循证评述", "财报"],
            "fallback_hosts": ["cas.cn", "kepuchina.cn"],
        },
        "mechanism": {
            "cues": ["为什么", "原因", "原理", "机制", "如何导致", "怎么回事", "有什么影响",
                     "危害"],
            "query_cues": ["科普", "原理"],
            "material_types": ["科普", "指南"],
            "fallback_hosts": ["kepuchina.cn", "cas.cn"],
        },
        "general": {
            "cues": [],
            "query_cues": [],
            "material_types": ["权威发布", "新闻"],
            "fallback_hosts": ["xinhuanet.com", "people.com.cn"],
        },
    },
    # 领域表 examples 之外的补充词（examples 只有 6 个，命中面太窄）；不重复 examples。
    # 人工维护的线索表：命中只用来给信源排序，排错了也只是多发一条检索词。
    "domain_keywords": {
        "public_health": ["传染", "疾病", "症状", "病毒", "就医", "药品", "健康",
                          "致病", "卫生"],
        "food_safety": ["食品", "饮料", "奶粉", "中毒", "保质期", "食用", "餐厅"],
        "technology": ["芯片", "电池", "显卡", "系统", "软件", "网络", "电脑",
                       "电动车"],
        "finance": ["基金", "银行", "贷款", "价格", "财报", "加息", "证券", "保险"],
        "policy_law": ["法律", "法院", "开庭", "诉讼"],
        "education": ["中考", "招生", "学校", "教师", "学生", "培训", "课程"],
        "social_events": ["失踪", "治安", "警方", "遇难", "坍塌", "车祸"],
        "environment": ["自来水", "污染", "空气", "噪声", "生态", "台风"],
        "history": ["历史", "博物馆", "朝代", "出土"],
        "international": ["总统", "议会", "战争", "外交", "欧盟", "美国"],
        "celebrity_entertainment": ["明星", "演员", "歌手", "导演", "演唱会", "球队"],
    },
}

#: 机构族判定用的公共二级后缀：www.nhc.gov.cn / nvidianews.nvidia.com 这类子域
#: 与主域算同一家机构，选站时不重复占名额
_PUBLIC_SLD = frozenset({"com", "gov", "org", "net", "edu", "ac", "mil", "co"})


# ---------------------------------------------------------------------------
# 配置与目录表加载
# ---------------------------------------------------------------------------

def _read_json(path: Path) -> Dict[str, Any]:
    """读 JSON 对象；缺失/损坏/不是对象 = 空字典（资源问题不该让流水线崩）。"""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return raw if isinstance(raw, dict) else {}


def load_catalog(path: Any = None) -> List[Dict[str, Any]]:
    """信源目录条目（skills/sources.json 的 sources 数组）；缺失/损坏 = 空列表。"""
    raw = _read_json(Path(path) if path else _SOURCES_PATH)
    rows = raw.get("sources")
    return [dict(row) for row in rows or [] if isinstance(row, dict)]


def load_taxonomy(path: Any = None) -> Dict[str, Any]:
    """领域表（skills/taxonomy.json）；缺失/损坏 = 空字典。"""
    return _read_json(Path(path) if path else _TAXONOMY_PATH)


def _str_list(value: Any, default: List[str]) -> List[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value
                if isinstance(item, str) and item.strip()]
    return list(default)


def _int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return int(default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _validate_kinds(value: Any, default: Dict[str, Any]) -> Dict[str, Any]:
    """分型策略逐个校验：枚举之外的分型丢弃（封闭枚举），缺键/坏类型回退内置默认。"""
    got = value if isinstance(value, dict) else {}
    out: Dict[str, Any] = {}
    for kind in KINDS:
        row = got.get(kind)
        row = row if isinstance(row, dict) else {}
        out[kind] = {field: _str_list(row.get(field), list(default[kind][field]))
                     for field in ("cues", "query_cues", "material_types", "fallback_hosts")}
    return out


def load_planner_config(path: Any = None) -> Dict[str, Any]:
    """加载 planner.json。缺键/坏类型逐键回退内置默认；返回新 dict，调用方可改。"""
    raw = _read_json(Path(path) if path else _PLANNER_PATH)
    out = copy.deepcopy(DEFAULT_PLANNER_CONFIG)
    if "site_restricted_max_hosts" in raw:
        out["site_restricted_max_hosts"] = min(
            8, max(1, _int(raw["site_restricted_max_hosts"],
                           out["site_restricted_max_hosts"])))
    if "followup_page_reserve" in raw:
        out["followup_page_reserve"] = min(
            100, max(0, _int(raw["followup_page_reserve"], out["followup_page_reserve"])))
    if "site_broken_after" in raw:
        out["site_broken_after"] = max(
            1, min(10, _int(raw["site_broken_after"], out["site_broken_after"])))
    out["variant_order"] = [
        item for item in _str_list(raw.get("variant_order"), out["variant_order"])
        if item in VARIANTS] or list(DEFAULT_PLANNER_CONFIG["variant_order"])
    tier = raw.get("official_tier")
    if isinstance(tier, str) and tier.strip():
        out["official_tier"] = tier.strip()
    if isinstance(raw.get("scores"), dict):
        for key in out["scores"]:
            if key in raw["scores"]:
                out["scores"][key] = _int(raw["scores"][key], out["scores"][key])
    out["domestic_region_cues"] = _str_list(raw.get("domestic_region_cues"),
                                            out["domestic_region_cues"])
    out["kinds"] = _validate_kinds(raw.get("kinds"), out["kinds"])
    keywords = raw.get("domain_keywords")
    if isinstance(keywords, dict):
        out["domain_keywords"] = {
            str(key).strip(): _str_list(value, [])
            for key, value in keywords.items() if str(key).strip()}
    return out


def _config(config: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    return config if isinstance(config, Mapping) else DEFAULT_PLANNER_CONFIG


# ---------------------------------------------------------------------------
# 1. 分型
# ---------------------------------------------------------------------------

def _norm(text: Any) -> str:
    return text.strip().lower() if isinstance(text, str) else ""


def classify_kind(text: Any, config: Optional[Mapping[str, Any]] = None) -> str:
    """子问题分型 → KINDS 之一。线索词命中数最高者胜，平手按枚举顺序，无线索 → general。"""
    body = _norm(text)
    if not body:
        return "general"
    kinds = (_config(config).get("kinds") or {})
    best, best_hits = "general", 0
    for kind in KINDS:
        spec = kinds.get(kind)
        cues = spec.get("cues") if isinstance(spec, dict) else None
        hits = sum(1 for cue in cues or [] if cue and _norm(cue) in body)
        if hits > best_hits:
            best, best_hits = kind, hits
    return best


# ---------------------------------------------------------------------------
# 2. 领域与地域
# ---------------------------------------------------------------------------

def match_domains(text: Any, taxonomy: Optional[Mapping[str, Any]],
                  config: Optional[Mapping[str, Any]]) -> List[str]:
    """主题文本命中的领域 id（命中数降序，同数按领域表顺序）；命中不了返回空列表。"""
    body = _norm(text)
    if not body:
        return []
    keywords = (_config(config).get("domain_keywords") or {})
    scored: List[tuple] = []
    entries = (taxonomy or {}).get("domains") if isinstance(taxonomy, Mapping) else None
    for index, entry in enumerate(entries or []):
        if not isinstance(entry, dict):
            continue
        domain_id = str(entry.get("id") or "").strip()
        if not domain_id or domain_id == "other":
            continue
        words = [str(item) for item in (entry.get("examples") or [])
                 if isinstance(item, str) and item.strip()]
        words += [str(item) for item in (keywords.get(domain_id) or [])
                  if isinstance(item, str) and item.strip()]
        # 去重：同一个词重复登记不该让它多记一次命中
        hits = sum(1 for word in dict.fromkeys(words) if _norm(word) in body)
        if hits:
            scored.append((-hits, index, domain_id))
    scored.sort()
    return [domain_id for _, _, domain_id in scored]


def region_prefers_global(region: Any, config: Optional[Mapping[str, Any]] = None) -> bool:
    """地域偏好：region 为空按国内；非空但不含国内线索才算偏海外。"""
    text = _norm(region)
    if not text:
        return False
    cues = (_config(config).get("domestic_region_cues") or [])
    return not any(cue and cue in text for cue in cues)


# ---------------------------------------------------------------------------
# 3. 选站
# ---------------------------------------------------------------------------

def _host(domain: Any) -> str:
    value = str(domain or "").strip().lower().rstrip(".")
    return value[4:] if value.startswith("www.") else value


def _family(host: str) -> str:
    """机构键：nvidia.com / nvidia.cn / nvidianews.nvidia.com 都算 nvidia 这一家。

    取"公共二级后缀（com/gov/org…）再往上一级"的标签，没有公共二级后缀就取主域
    标签：www.nhc.gov.cn → nhc、tech.gmw.cn → gmw、people.com.cn → people。
    """
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in _PUBLIC_SLD:
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else host


def select_hosts(kind: str, domains: Iterable[str], region: Any,
                 catalog: List[Mapping[str, Any]],
                 config: Optional[Mapping[str, Any]] = None) -> List[str]:
    """给一类子问题选锚点站（按优先级排好）。

    只在 anchor=true 的条目里选，且只取得正分的。排序：得分最高的排第一；另一类
    （官方权威 ↔ 权威媒体/辟谣平台）里得分最高的排第二——通报原文和报道/核查是
    两类材料，各留一个名额；其余按得分。领域标签不全，所以"对不上"只不加分。
    没有站得正分时退到策略表的兜底站；兜底站也必须是目录锚点，否则丢弃。
    结果可能为空——那就不出 site 变体，不硬凑。
    """
    cfg = _config(config)
    kinds = (cfg.get("kinds") or {})
    spec = kinds.get(kind if kind in KINDS else "general")
    spec = spec if isinstance(spec, dict) else {}
    wanted_types = set(spec.get("material_types") or [])
    wanted_domains = {str(item).strip() for item in (domains or []) if str(item).strip()}
    wants_global = region_prefers_global(region, cfg)
    scores = cfg.get("scores") or {}
    official_tier = str(cfg.get("official_tier") or "")

    anchors: List[str] = []
    scored: List[tuple] = []       # (-得分, 目录顺序, 域名, 是否官方权威档)
    for index, entry in enumerate(catalog or []):
        if not isinstance(entry, Mapping) or not entry.get("anchor"):
            continue
        host = _host(entry.get("domain"))
        if not host:
            continue
        anchors.append(host)
        tier = str(entry.get("tier") or "")
        is_official = tier == official_tier
        points = 0
        if wanted_types & {str(item) for item in (entry.get("material_types") or [])}:
            points += int(scores.get("material_match", 0))
        if wanted_domains:
            matched = wanted_domains & {str(item) for item in (entry.get("domains") or [])}
            points += len(matched) * int(scores.get("domain_match", 0))
        if is_official:
            points += int(scores.get("official_tier", 0))
        regions = {str(item) for item in (entry.get("regions") or [])}
        if ("GLOBAL" if wants_global else "CN") in regions:
            points += int(scores.get("region_match", 0))
        scored.append((-points, index, host, is_official))
    scored.sort()

    positive = [row for row in scored if row[0] < 0]
    ordered: List[tuple] = []
    if positive:
        ordered.append(positive[0])
        other_class = next((row for row in positive[1:]
                            if row[3] != positive[0][3]), None)
        if other_class is not None:
            ordered.append(other_class)
        ordered.extend(row for row in positive[1:] if row not in ordered)

    out: List[str] = []
    taken_families: set = set()
    for row in ordered:
        family = _family(row[2])
        if family in taken_families:
            continue
        taken_families.add(family)
        out.append(row[2])
    if not out:
        for host in spec.get("fallback_hosts") or []:
            value = _host(host)
            if value in anchors and value not in out:
                out.append(value)
    return out[:max(1, int(cfg.get("site_restricted_max_hosts") or 3))]


# ---------------------------------------------------------------------------
# 4. 造检索词与排预算
# ---------------------------------------------------------------------------

def _sub_questions(scope: Any) -> List[tuple]:
    """scope.sub_questions → [(sq_id, 文本)]；形状不对的行跳过。"""
    rows = scope.get("sub_questions") if isinstance(scope, Mapping) else None
    out: List[tuple] = []
    for index, row in enumerate(rows or [], start=1):
        if isinstance(row, Mapping):
            sq_id, text = str(row.get("sq_id") or "").strip(), row.get("text")
        else:
            sq_id, text = "", row
        out.append((sq_id or f"SQ{index}", text))
    return out


def clean_query(text: Any) -> str:
    """模型/用户文本进检索词前的清洗：先脱敏，再剥范围操作符（site: 只许代码加）。"""
    if not isinstance(text, str):
        return ""
    return strip_query_operators(strip_pii(text)).strip()


def _norm_or_empty(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _topic_domains(scope: Any, topic: str, questions: List[tuple],
                   taxonomy: Mapping[str, Any], cfg: Mapping[str, Any]) -> List[str]:
    """整个主题的领域：拿"研究问题 + 主题 + 全部子问题"的文本去命中领域表。

    一次运行共用一组领域（子问题太短，单看认不出来）。分型线索词（规定/办法）会
    让政策类领域略占便宜，但领域只用来给信源排序，排错了也只是多发一条检索词。
    """
    text = " ".join([
        _norm_or_empty(scope.get("question") if isinstance(scope, Mapping) else ""),
        _norm_or_empty(topic),
        *[text for _, text in questions if isinstance(text, str)]])
    return match_domains(text, taxonomy, cfg)


def _per_question_steps(scope: Any, topic: str, region: Any, catalog: List[Mapping[str, Any]],
                        taxonomy: Mapping[str, Any], cfg: Mapping[str, Any],
                        skip_site: bool = False) -> List[tuple]:
    """每个子问题各自完整的变体序列：[(sq_id, [{"variant","host","key","query"}])]。

    skip_site：检索后端不按 site: 限定返回结果——不出 site 变体，且退回"子问题原文
    优先、线索词其次"的现状顺序（定向检索指望不上，检索词越接近现状越稳）。
    """
    kinds = (cfg.get("kinds") or {})
    questions = _sub_questions(scope)
    domains = _topic_domains(scope, topic, questions, taxonomy, cfg)
    out: List[tuple] = []
    for sq_id, text in questions:
        query = clean_query(text)
        if not query:
            continue
        kind = classify_kind(text, cfg)
        hosts = select_hosts(kind, domains, region, catalog, cfg)
        spec = kinds.get(kind) if isinstance(kinds.get(kind), dict) else {}
        cues = " ".join(str(item).strip() for item in (spec.get("query_cues") or [])
                        if str(item).strip())
        steps: List[Dict[str, str]] = []
        site_index = 0
        # 后端不认 site: 时退回"子问题原文优先"的现状顺序（线索词变体排在其后）：
        # 定向检索已经指望不上，检索词越接近现状越稳
        order = ["neutral", "cue"] if skip_site else list(cfg.get("variant_order") or [])
        for variant in order:
            if variant == "site" and skip_site:
                continue
            if variant == "site":
                if site_index >= len(hosts):
                    continue
                host = hosts[site_index]
                query_text, key = f"site:{host} {query}", f"site:{site_index}"
                site_index += 1
            elif variant == "cue":
                if not cues:
                    continue
                host, query_text, key = "", f"{query} {cues}", "cue:0"
            elif variant == "neutral":
                host, query_text, key = "", query, "neutral:0"
            else:
                continue
            steps.append({"sq_id": sq_id, "variant": variant, "host": host,
                          "key": key, "query": query_text})
        out.append((sq_id, steps))
    return out


def plan_queries(scope: Any, *, topic: str = "", region: Any = "",
                 catalog: Optional[List[Mapping[str, Any]]] = None,
                 taxonomy: Optional[Mapping[str, Any]] = None,
                 config: Optional[Mapping[str, Any]] = None,
                 rules: Optional[Mapping[str, Any]] = None,
                 tried: Optional[Mapping[str, Iterable[str]]] = None,
                 evidence_by_sq: Optional[Mapping[str, int]] = None,
                 budget_left: Optional[int] = None,
                 site_broken: bool = False) -> List[Dict[str, str]]:
    """本轮要发的检索步骤（已排好序、已截断）。

    每步 {"sq_id", "query", "variant", "host", "key"}：sq_id 是子问题 id（模型另写的
    中性检索词不归属，sq_id 为空串）；key 是"变体:序号"，用来记哪些已经发过。

    首轮（tried 为空）：每个子问题的第一个变体 → 模型的中性检索词 → 各子问题剩下的
    变体广度优先。补检索轮（tried 非空）：只给 evidence_by_sq 里仍为 0 的子问题发
    没试过的变体（什么算"有证据"由调用方决定；流水线传已核验证据数）；没发过的
    中性检索词仍排在各目标子问题的第一个变体之后。
    site_broken：检索后端不认 site: 限定，不再排 site 变体。
    条数上限 = min(per_question_max_queries × max_sub_questions, 剩余检索预算)。
    """
    cfg = _config(config)
    per_question = _per_question_steps(scope, topic, region, list(catalog or []),
                                       taxonomy or {}, cfg, skip_site=site_broken)
    done = {str(key): {str(item) for item in (value or [])}
            for key, value in (tried or {}).items()}
    counts = evidence_by_sq or {}
    followup = bool(done)
    targets = [(sq_id, steps) for sq_id, steps in per_question
               if not followup or not counts.get(sq_id)]

    ordered: List[Dict[str, str]] = []
    depth = max((len(steps) for _, steps in targets), default=0)
    # 没有任何目标子问题（都清洗成了空串）时，模型的中性检索词仍然是唯一的检索依据
    if not targets:
        ordered.extend(_llm_steps(scope, done.get("", set())))
    for index in range(depth):
        for sq_id, steps in targets:
            # 各子问题的变体条数不一定相同（general 没有线索词，就少一个 cue 变体）
            if index >= len(steps):
                continue
            step = steps[index]
            if step["key"] not in done.get(sq_id, set()):
                ordered.append(step)
        if index == 0:
            # 模型的中性检索词排在各子问题第一个变体之后；只要还没发过就排上
            # （首轮被预算截掉的话，补检索轮还有机会）
            ordered.extend(_llm_steps(scope, done.get("", set())))

    out: List[Dict[str, str]] = []
    seen: set = set()
    for step in ordered:
        if step["query"] in seen:
            continue
        seen.add(step["query"])
        out.append(dict(step))
    cap = int((rules or {}).get("per_question_max_queries", 2) or 2)
    limit = max(cap * int((rules or {}).get("max_sub_questions", 4) or 4), cap)
    if budget_left is not None:
        limit = min(limit, max(0, int(budget_left)))
    return out[:limit]


def _llm_steps(scope: Any, done: set) -> List[Dict[str, str]]:
    """模型在范围阶段写的中性检索词（不归属子问题；每个只发一次）。"""
    rows = scope.get("queries") if isinstance(scope, Mapping) else None
    out: List[Dict[str, str]] = []
    for index, raw in enumerate(rows or []):
        query = clean_query(raw)
        if query and f"llm:{index}" not in done:
            out.append({"sq_id": "", "variant": "llm", "host": "",
                        "key": f"llm:{index}", "query": query})
    return out


def plan_overview(scope: Any, *, topic: str = "", region: Any = "",
                  catalog: Optional[List[Mapping[str, Any]]] = None,
                  taxonomy: Optional[Mapping[str, Any]] = None,
                  config: Optional[Mapping[str, Any]] = None) -> List[Dict[str, Any]]:
    """规划结果的人读视图：每个子问题的分型、候选站、完整变体序列（不受预算截断）。"""
    cfg = _config(config)
    questions = _sub_questions(scope)
    domains = _topic_domains(scope, topic, questions, taxonomy or {}, cfg)
    texts = dict(questions)
    out: List[Dict[str, Any]] = []
    for sq_id, steps in _per_question_steps(scope, topic, region, list(catalog or []),
                                            taxonomy or {}, cfg):
        text = texts.get(sq_id)
        text = text if isinstance(text, str) else ""
        out.append({
            "sq_id": sq_id, "text": text,
            "kind": classify_kind(text, cfg),
            "domains": list(domains),
            "hosts": list(dict.fromkeys(step["host"] for step in steps if step["host"])),
            "steps": [{"variant": step["variant"], "host": step["host"],
                       "query": step["query"]} for step in steps],
        })
    return out
