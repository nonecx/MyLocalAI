# -*- coding: utf-8 -*-
"""资料收集检索规划器的离线对比：基线（规划器关闭）vs 规划器开启。

**这是合成语料上的机制验证，不是效果评测。** 全程离线：不联网、不调用模型。
搜索引擎、网页、模型输出都是本脚本里写死的模拟，两臂用同一套模拟、同一份默认
预算，唯一差别是 `rules={"planner_enabled": ...}`。

验证的机制只有一句话：按子问题分型去目录锚点站做 site: 定向检索，能不能在
噪声页占优的检索结果里，保证每个子问题都拿到一条能支撑关键发现的锚点证据。

模拟世界的假设（都是人写的，读结果前先看这几条）：
  1. 相关度 = 查询与网页（标题权重 ×2 + 正文）的字符二元组重叠率，是简化的词法
     模型，不是任何真实搜索引擎的排序；
  2. 噪声页（自媒体/论坛）的相关度乘一个系数 `噪声系数`：模拟自媒体堆关键词、
     时效与互动量带来的排序优势。1.00 = 与锚点页同等相关；越大噪声越靠前；
  3. `遵守site:` = 引擎是否认 site: 限定；"否" 时 site: 记号被丢弃，定向检索退化成
     普通检索；
  4. 语料、分型线索表、选站规则都出自同一作者，存在"按自己的规则出题"的偏差；
  5. 模型桩是确定性的：每页摘一句逐字引文；综述给每条证据各写一条发现，由代码
     决定它成为关键发现还是线索；
  6. 没有相关性过滤：定向检索会把目标站上沾一点边的页面带回来（相关度只要过很低的
     阈值），模型桩照样摘出引文，流水线把它记到发起检索的那个子问题名下。所以
     "锚点子问题"给两个口径——报告（按检索步骤归属）与真实（按语料标注），结论以
     真实口径为准。

用法（仓库根目录）：
    .venv\\Scripts\\python.exe -X utf8 scripts\\compare_research_planner.py
    ... --show-plan          另打印第一个主题的规划结果（分型/领域/选站/检索词）
    ... --sweep              另打印"锚点子问题数 随 噪声系数 变化"的曲线
    ... --json 路径          结果另存 JSON
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from mylocalai.assistant.skills.collect_core import classify_source, load_authority_config  # noqa: E402
from mylocalai.assistant.skills.research import ResearchSkills  # noqa: E402
from mylocalai.assistant.skills.research.pipeline import _dynamic_classes  # noqa: E402
from mylocalai.assistant.skills.research.planner import (  # noqa: E402
    load_catalog, load_planner_config, load_taxonomy, plan_overview)

#: 固定时钟与抓取时点：结果里不出现任何随运行变化的字段
CLOCK = "2026-12-12T12:00:00+08:00"
FETCHED_AT = "2026-12-12T11:00:00+08:00"
PUBLISHED_AT = "2026-06-01"

#: 默认网格：噪声系数 × 是否遵守 site:
NOISE_BOOSTS = (1.0, 1.15, 1.3)
SWEEP_BOOSTS = (0.8, 0.9, 1.0, 1.05, 1.1, 1.2, 1.3, 1.5, 1.75, 2.0)

#: 噪声站（全部是会被真实代码判成 unverified 的域名，启动时会核对）
NOISE_HOSTS = ("weibo.com", "zhihu.com", "toutiao.com", "sohu.com", "baidu.com",
               "weixin.qq.com", "163.com", "sina.com.cn", "bilibili.com",
               "douban.com", "xueqiu.com", "tieba.baidu.com")
NOISE_PER_QUESTION = 8
NOISE_TITLES = (
    "{key}？网友炸锅了",
    "网传{key}，真相让人震惊",
    "重磅：{key}背后的真相",
    "{key}？知情人这样说",
    "速看：{key}到底是怎么回事",
    "独家：{key}，内部消息",
    "{key}？网友求证",
    "转疯了！{key}，评论区吵翻",
)

#: 合成语料：每个主题 = 模型会给出的范围 + 各子问题的锚点页/已登记非锚点页。
#: anchors / registered 每行：(主机, 路径, 标题, [正文句子], 子问题序号从 1 起)
#: 第一句正文是模型桩会摘的引文（逐字来自正文，能过 anchor_quote）。
SCENARIOS: List[Dict[str, Any]] = [
    {
        "id": "water",
        "label": "自来水余氯传闻",
        "topic": "2026年杭州余杭区自来水余氯超标传闻",
        "region": "杭州余杭区",
        "scope": {
            "state": "ok",
            "scope": "自来水余氯超标传闻的官方回应与检测数据",
            "scope_basis": "自来水余氯超标传闻",
            "time_window": "2026年",
            "region": "杭州余杭区",
            "sub_questions": [
                {"text": "网传余氯超标致多人不适的说法是否属实"},
                {"text": "当地水务部门有没有官方通报检测结果"},
                {"text": "自来水余氯的限值标准是多少"},
                {"text": "余氯为什么会超标、对健康有什么影响"},
            ],
            "queries": ["自来水 余氯 检测", "余氯 超标 通报"],
        },
        "keys": ["余氯超标致多人不适", "余杭自来水官方通报检测结果",
                 "自来水余氯限值标准", "余氯超标原因和健康影响"],
        "anchors": [
            ("www.piyao.org.cn", "/py/2026/0601", "辟谣：网传余氯超标致多人不适的说法没有检测数据支持",
             ["经核查，网传余氯超标致多人不适的说法没有检测数据支持。",
              "当地疾控部门未接到相关集中就诊报告。",
              "请以官方通报的检测结果为准。"], 1),
            ("www.kepuchina.cn", "/news/0602", "核查：自来水余氯超标致人不适的说法缺少证据",
             ["科学核查发现，自来水余氯超标致人不适的说法目前缺少证据。",
              "余氯在标准限值内不会造成所述的急性症状。"], 1),
            ("www.xinhuanet.com", "/2026-0601/c", "杭州余杭：当地水务部门官方通报检测结果",
             ["当地水务部门已官方通报检测结果，余氯指标符合标准。",
              "通报称已在全区增设采样点并公开检测数据。"], 2),
            ("www.thepaper.cn", "/newsDetail_0603", "余杭自来水余氯争议调查：水务部门官方通报检测结果",
             ["记者调查显示，当地水务部门官方通报的自来水检测结果为合格。",
              "多位居民表示已看到官方通报的检测结果。"], 2),
            ("www.nhc.gov.cn", "/sps/0604", "生活饮用水卫生标准问答：出厂水余氯限值",
             ["生活饮用水卫生标准对出厂水余氯设有上限值，具体数值以标准原文为准。",
              "标准同时规定了管网末梢水余氯的下限。"], 3),
            ("www.gmw.cn", "/health/0605", "自来水余氯限值标准是多少",
             ["自来水余氯限值由生活饮用水卫生标准规定，出厂水与末梢水要求不同。",
              "各地水务部门按该标准检测并公示。"], 3),
            ("www.chinacdc.cn", "/jkzt/0606", "余氯为什么会超标：对健康有什么影响",
             ["余氯为什么会超标：常见原因是加氯量与水质变化不匹配。",
              "余氯超标对健康有什么影响取决于暴露水平，疾控部门建议关注官方检测公示。"], 4),
            ("www.cas.cn", "/kx/0607", "余氯为什么会超标、对健康有什么影响",
             ["自来水余氯为什么会超标：加氯量控制不当是常见原因。",
              "余氯在输水过程中会逐步衰减，对健康有什么影响与浓度有关。"], 4),
        ],
        "registered": [
            ("dxy.cn", "/article/0608", "余氯对健康有什么影响",
             ["余氯对健康的影响与浓度和暴露时间有关。"], 4),
        ],
    },
    {
        "id": "milk",
        "label": "婴儿奶粉传闻",
        "topic": "网传某品牌婴儿奶粉致婴儿肠道不适",
        "region": "",
        "scope": {
            "state": "ok",
            "scope": "某品牌婴儿奶粉致婴儿肠道不适传闻的调查情况",
            "scope_basis": "婴儿奶粉致婴儿肠道不适",
            "time_window": "",
            "region": "",
            "sub_questions": [
                {"text": "网传某品牌婴儿奶粉致婴儿肠道不适的说法是否属实"},
                {"text": "市场监管部门有没有对某品牌婴儿奶粉通报抽检结果"},
                {"text": "婴儿奶粉的微生物限量标准是多少"},
                # 故意不带任何分型线索词：模型完全可能这样拆，看分型落到 general 时会怎样
                {"text": "婴儿奶粉与肠道不适的关系"},
            ],
            "queries": ["婴儿奶粉 肠道不适 抽检", "婴儿奶粉 微生物 限量"],
        },
        "keys": ["婴儿奶粉致婴儿肠道不适", "婴儿奶粉抽检结果通报",
                 "婴儿奶粉微生物限量标准", "婴儿奶粉与肠道不适研究数据"],
        "anchors": [
            ("www.piyao.org.cn", "/py/2026/0701", "辟谣：网传婴儿奶粉致婴儿肠道不适的说法尚无检测依据",
             ["经核查，网传某品牌婴儿奶粉致婴儿肠道不适的说法尚无检测依据。",
              "监管部门表示抽检结果将另行通报。"], 1),
            ("www.kepuchina.cn", "/news/0702", "网传婴儿奶粉致婴儿肠道不适的说法缺少证据",
             ["科学核查发现，网传婴儿奶粉致婴儿肠道不适的说法目前缺少证据。",
              "喂养方式与个体差异同样影响婴儿肠道反应。"], 1),
            ("www.samr.gov.cn", "/xw/0703", "市场监管总局通报某品牌婴儿奶粉抽检结果",
             ["市场监管总局通报某品牌婴儿奶粉抽检结果，所检项目符合食品安全国家标准。",
              "通报同时公布了抽检批次与检验机构。"], 2),
            ("www.xinhuanet.com", "/2026-0703/c", "某品牌婴儿奶粉抽检结果公布",
             ["某品牌婴儿奶粉的抽检结果已公布，未发现不符合标准的批次。",
              "监管部门称将继续跟踪。"], 2),
            ("www.nhc.gov.cn", "/sps/0704", "婴儿配方食品标准问答：微生物限量",
             ["婴儿配方食品标准对微生物指标设有限量要求，具体数值以标准原文为准。",
              "标准涵盖阪崎肠杆菌等指标。"], 3),
            ("www.cas.cn", "/kx/0705", "婴儿奶粉与肠道不适的关系有哪些研究数据",
             ["研究数据显示，婴儿奶粉与肠道不适的关系并不明确。",
              "现有研究多为观察性设计，喂养方式与个体差异同样影响婴儿肠道反应。"], 4),
        ],
        "registered": [
            ("dxy.cn", "/article/0706", "婴儿奶粉与肠道不适：医生怎么说",
             ["多数婴儿肠道不适与喂养不当或过敏有关。"], 1),
        ],
    },
    {
        "id": "phone",
        "label": "手机电池传闻",
        "topic": "网传某新款手机电池存在爆炸风险",
        "region": "",
        "scope": {
            "state": "ok",
            "scope": "某新款手机电池爆炸风险传闻的核查情况",
            "scope_basis": "手机电池存在爆炸风险",
            "time_window": "",
            "region": "",
            "sub_questions": [
                {"text": "网传某新款手机电池存在爆炸风险的说法是否属实"},
                {"text": "厂商有没有对电池爆炸风险作出官方回应"},
                {"text": "手机锂电池的安全标准是什么"},
                {"text": "手机电池为什么会起火、有什么危害"},
            ],
            "queries": ["手机电池 爆炸风险", "锂电池 起火 原因"],
        },
        "keys": ["手机电池存在爆炸风险", "手机电池爆炸风险官方回应",
                 "手机锂电池安全标准", "手机电池起火原因和危害"],
        "anchors": [
            ("www.piyao.org.cn", "/py/2026/0801", "辟谣：网传某款手机电池存在爆炸风险的说法没有检测依据",
             ["经核查，网传某款手机电池存在爆炸风险的说法没有检测依据。",
              "未检索到监管部门或检测机构的相关报告。"], 1),
            ("www.xinhuanet.com", "/2026-0802/c", "手机厂商有没有对电池爆炸风险作出官方回应",
             ["手机厂商已对电池爆炸风险作出官方回应，称其电池通过了国家强制性安全认证。",
              "厂商表示将公开部分检测报告。"], 2),
            ("www.gmw.cn", "/tech/0803", "手机锂电池安全标准是什么",
             ["手机锂电池需通过强制性安全标准中的滥用测试项目。",
              "标准对过充、短路、挤压等情形提出了要求。"], 3),
            ("www.cas.cn", "/kx/0804", "手机电池为什么会起火",
             ["锂电池起火多与内部短路和热失控有关。",
              "外力损伤与制造缺陷是常见诱因。"], 4),
        ],
        "registered": [
            ("guokr.com", "/article/0805", "锂电池热失控是怎么回事",
             ["锂电池热失控是一连串放热反应。"], 4),
        ],
    },
]

#: 与语料无关的干扰页（少量，主要验证相关度阈值把它们挡在外面）
OFFTOPIC_TITLES = ("明星综艺路透引热议", "周末天气适合出行吗", "某地马拉松报名开始",
                   "新款电动车续航实测", "博物馆新展下周开幕")


# ---------------------------------------------------------------------------
# 语料装配
# ---------------------------------------------------------------------------

def _doc(host: str, path: str, title: str, sentences: Sequence[str], sq: Optional[int]
         ) -> Dict[str, Any]:
    return {"url": f"https://{host}{path}", "host": host, "title": title,
            "body": "".join(sentences), "quote": sentences[0],
            "sq": f"SQ{sq}" if sq else ""}


def build_docs(scenario: Dict[str, Any]) -> List[Dict[str, Any]]:
    docs: List[Dict[str, Any]] = []
    for host, path, title, sentences, sq in scenario["anchors"]:
        docs.append(_doc(host, path, title, sentences, sq))
    for host, path, title, sentences, sq in scenario["registered"]:
        docs.append(_doc(host, path, title, sentences, sq))
    # 噪声页：每个子问题 NOISE_PER_QUESTION 篇，轮着换站，标题模板各不相同
    for offset, key in enumerate(scenario["keys"]):
        for index in range(NOISE_PER_QUESTION):
            host = NOISE_HOSTS[(offset * 3 + index) % len(NOISE_HOSTS)]
            title = NOISE_TITLES[index].format(key=key)
            docs.append(_doc(
                host, f"/n/{offset + 1}-{index}", title,
                [f"{title}。", f"最近网传{key}，很多网友都在问{key}到底是怎么回事。",
                 f"小编注意到，{key}的说法在几个群里传得很快。"], offset + 1))
    for index, title in enumerate(OFFTOPIC_TITLES):
        host = NOISE_HOSTS[index % len(NOISE_HOSTS)]
        docs.append(_doc(host, f"/o/{index}", title,
                         [f"{title}。", "评论区里大家各说各的看法。"], None))
    titles = [doc["title"] for doc in docs]
    if len(set(titles)) != len(titles):
        raise SystemExit("语料里的标题必须唯一（模型桩按正文定位页面）")
    return docs


#: 目录锚点域名（信源目录里 anchor=true 的条目）；语料里落在这些域名上的页就是锚点页
_ANCHOR_DOMAINS: frozenset = frozenset(
    str(row.get("domain") or "") for row in load_catalog() if row.get("anchor"))


def _is_anchor_host(host: str) -> bool:
    bare = host[4:] if host.startswith("www.") else host
    return bare in _ANCHOR_DOMAINS


def check_premises(docs: List[Dict[str, Any]]) -> None:
    """模拟的前提：锚点页被真实代码判成目录锚点，其余全部未核验且不走动态核验。

    与流水线同一判定顺序：目录锚点直接采信，不看权威类别；目录外的才看会不会
    触发动态核验（会核验的域名不进语料，免得模拟里冒出真实代码才会给的信号）。
    """
    config = load_authority_config()
    dynamic = _dynamic_classes(config)
    for doc in docs:
        info = classify_source(doc["url"], authority_config=config)
        if _is_anchor_host(doc["host"]):
            if info.verification != "catalog_anchor":
                raise SystemExit(f"语料前提不成立：{doc['host']} 的核验方式是 {info.verification}")
            continue
        if info.authority_class in dynamic:
            raise SystemExit(f"语料前提不成立：{doc['host']} 会触发动态核验")
        if info.verification != "unverified":
            raise SystemExit(f"语料前提不成立：{doc['host']} 不是未核验")


#: 锚点页对自己的子问题必须词法上对得上：相关度太低的"锚点页"连定向检索都搜不到，
#: 那是语料写坏了（用词和子问题不一致），不是被测机制的性质
MIN_GOLD_RELEVANCE = 0.35


def check_gold_docs() -> None:
    for scenario in SCENARIOS:
        questions = scenario["scope"]["sub_questions"]
        for doc in build_docs(scenario):
            if not doc["sq"] or not _is_anchor_host(doc["host"]):
                continue
            index = int(doc["sq"][2:]) - 1
            score = relevance(questions[index]["text"], doc)
            if score < MIN_GOLD_RELEVANCE:
                raise SystemExit(
                    f"语料写坏了：{scenario['id']} {doc['sq']} 的锚点页《{doc['title']}》"
                    f"与子问题的相关度只有 {score:.2f}（应 ≥ {MIN_GOLD_RELEVANCE}）")


# ---------------------------------------------------------------------------
# 模拟搜索引擎 / 取页 / 模型
# ---------------------------------------------------------------------------

_SITE_RE = re.compile(r"^site:([a-z0-9.-]+)\s+(.+)$", re.I)
_PUNCT_RE = re.compile(r"[\s，。、；：！？,.;:!?“”\"'（）()《》【】?]")
MIN_RELEVANCE = 0.2


def _bigrams(text: str) -> set:
    text = _PUNCT_RE.sub("", text.lower())
    return {text[i:i + 2] for i in range(len(text) - 1)}


def relevance(query: str, doc: Dict[str, Any]) -> float:
    """查询与网页的字符二元组重叠率（标题权重 ×2）。"""
    wanted = _bigrams(query)
    if not wanted:
        return 0.0
    title, body = _bigrams(doc["title"]), _bigrams(doc["body"])
    hits = sum(1 for item in wanted if item in body)
    hits += 2 * sum(1 for item in wanted if item in title)
    return hits / (3.0 * len(wanted))


class SimEngine:
    """模拟搜索引擎：词法相关度 × 噪声系数，可选遵守 site: 限定。"""

    def __init__(self, docs: List[Dict[str, Any]], *, honour_site: bool,
                 noise_boost: float, anchor_hosts: set) -> None:
        self.docs = docs
        self.honour_site = honour_site
        self.noise_boost = noise_boost
        self.anchor_hosts = anchor_hosts
        self.calls: List[str] = []

    def search(self, query: str, k: int = 8) -> Dict[str, Any]:
        self.calls.append(query)
        content, site = query, ""
        match = _SITE_RE.match(query.strip())
        if match:
            site, content = match.group(1).lower(), match.group(2)
            if not self.honour_site:
                site = ""          # 引擎不认 site:：记号丢弃，退化成普通检索
        scored: List[tuple] = []
        for index, doc in enumerate(self.docs):
            if site and not (doc["host"] == site or doc["host"].endswith("." + site)):
                continue
            score = relevance(content, doc)
            if score < MIN_RELEVANCE:
                continue
            if doc["host"] not in self.anchor_hosts:
                score *= self.noise_boost
            scored.append((-score, index))
        scored.sort()
        rows = [{"url": self.docs[index]["url"], "title": self.docs[index]["title"],
                 "snippet": self.docs[index]["body"][:60], "rank": rank + 1,
                 "published_at": PUBLISHED_AT}
                for rank, (_, index) in enumerate(scored[:max(1, int(k))])]
        return {"results": rows, "degraded": False, "error": ""}


class SimWeb:
    """模拟取页：只认语料里的 URL。"""

    def __init__(self, docs: List[Dict[str, Any]]) -> None:
        self.by_url = {doc["url"]: doc for doc in docs}
        self.calls: List[str] = []

    def fetch(self, url: str, **_: Any) -> Dict[str, Any]:
        self.calls.append(url)
        doc = self.by_url.get(url)
        if doc is None:
            return {"status": "error", "category": "not_found", "detail": "语料里没有这个页面",
                    "url": url, "final_url": ""}
        return {"status": "ok", "url": url, "final_url": url,
                "domain": doc["host"][4:] if doc["host"].startswith("www.") else doc["host"],
                "title": doc["title"], "text": doc["body"], "content_type": "text/html",
                "bytes": len(doc["body"]), "hops": [], "fetched_at": FETCHED_AT,
                "published_at": PUBLISHED_AT}


_EVIDENCE_ID_RE = re.compile(r"(?m)^(E\d+)\s")
_TITLE_RE = re.compile(r"《([^》]*)》")


class StubLLM:
    """确定性模型桩：范围 → 给定范围；摘录 → 该页第一句；综述 → 每条证据一条发现。

    只做"提取"：引文逐字来自正文；一条发现能不能成为关键发现，由流水线代码按
    证据核验方式决定。综述调用次数就是运行的轮数。
    """

    def __init__(self, scenario: Dict[str, Any], docs: List[Dict[str, Any]]) -> None:
        self.scope = scenario["scope"]
        self.docs = docs
        self.synth_calls = 0

    def __call__(self, system: str, user: str) -> Any:
        system = system.rstrip()
        if system.endswith("不给数值分。") and '"state"' in system:
            return self.scope, ""
        if '"key_findings"' in system and system.endswith("不得出现真假判定词。"):
            return self._synthesize(user)
        return self._extract(user)

    def _extract(self, user: str) -> Any:
        for doc in self.docs:
            if doc["body"][:24] and doc["body"][:24] in user:
                return {"items": [{"quote": doc["quote"], "summary": "该页的一句原话",
                                   "role": "fact"}]}, ""
        return {"items": []}, ""

    def _synthesize(self, user: str) -> Any:
        self.synth_calls += 1
        ids = _EVIDENCE_ID_RE.findall(user)
        titles = _TITLE_RE.findall(user)
        findings = []
        for index, evidence_id in enumerate(ids):
            title = titles[index] if index < len(titles) else ""
            findings.append({"statement": f"《{title}》记载了与子问题有关的情况",
                             "evidence_ids": [evidence_id]})
        return {
            "key_findings": findings,
            "leads": [],
            "timeline": [],
            "conflicts": [],
            "analysis": {"text": "以上按来源分别列出已读资料记载的内容。",
                         "evidence_ids": list(ids)},
            "followups": [],
        }


# ---------------------------------------------------------------------------
# 跑一臂 + 指标
# ---------------------------------------------------------------------------

def run_arm(scenario: Dict[str, Any], docs: List[Dict[str, Any]], planner: bool, *,
            honour_site: bool = True, noise_boost: float = 1.0) -> Dict[str, Any]:
    engine = SimEngine(docs, honour_site=honour_site, noise_boost=noise_boost,
                       anchor_hosts={doc["host"] for doc in docs if _is_anchor_host(doc["host"])})
    web = SimWeb(docs)
    llm = StubLLM(scenario, docs)
    skills = ResearchSkills(rules={"planner_enabled": planner},
                            search_fn=engine.search, fetch_fn=web.fetch,
                            llm_fn=llm, clock=lambda: CLOCK)
    result = skills.run(scenario["topic"])

    data = result["data"]
    evidence = data["evidence"]
    by_url = {doc["url"]: doc for doc in docs}
    total = len(scenario["scope"]["sub_questions"])
    reported = [sq for sq in data["sub_questions"] if sq["status"] == "covered"]
    anchor_sq = {ev.get("sq_id") for ev in evidence
                 if ev.get("verification") == "catalog_anchor" and ev.get("sq_id")}
    gold, anchor_gold = set(), set()
    for ev in evidence:
        doc = by_url.get(ev.get("url") or "")
        if doc is None or not doc["sq"]:
            continue
        gold.add(doc["sq"])
        if ev.get("verification") == "catalog_anchor":
            anchor_gold.add(doc["sq"])
    anchor_evidence = sum(1 for ev in evidence if ev.get("verification") == "catalog_anchor")
    leads = {evidence_id for lead in data["leads"]
             for evidence_id in lead.get("evidence_ids") or []}
    return {
        "status": result["status"],
        "reported_covered": len(reported),
        "gold_covered": len(gold),
        "anchor_sq": len(anchor_sq),
        "anchor_gold_sq": len(anchor_gold),
        "sub_questions": total,
        "evidence": len(evidence),
        "anchor_evidence": anchor_evidence,
        "anchor_share": round(anchor_evidence / len(evidence), 3) if evidence else 0.0,
        "findings": len(data["key_findings"]),
        "authoritative": sum(1 for f in data["key_findings"]
                             if f.get("support_level") == "authoritative"),
        "leads": len(leads),
        "searches": int(result["audit"]["searches"]),
        "pages": int(result["audit"]["pages"]),
        "llm_calls": int(result["audit"]["llm_calls"]),
        "rounds": llm.synth_calls,
        "queries": list(engine.calls),
    }


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------

def _pad(text: str, width: int) -> str:
    shown = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(text))
    return str(text) + " " * max(0, width - shown)


HEADERS = ("场景", "遵守site:", "噪声系数", "臂", "报告覆盖", "真实覆盖",
           "锚点子问题(报告/真实)", "锚点证据占比", "关键发现(权威)", "线索",
           "检索", "读页", "模型", "轮", "状态")
WIDTHS = (16, 9, 8, 5, 8, 8, 20, 12, 14, 5, 5, 5, 5, 4, 11)


def render_row(values: Sequence[Any]) -> str:
    return " ".join(_pad(value, width) for value, width in zip(values, WIDTHS)).rstrip()


def metrics_row(scenario: Dict[str, Any], honour_site: bool, noise_boost: float,
                arm: str, metrics: Dict[str, Any]) -> List[Any]:
    total = metrics["sub_questions"]
    return [scenario["label"], "是" if honour_site else "否", f"{noise_boost:.2f}", arm,
            f"{metrics['reported_covered']}/{total}", f"{metrics['gold_covered']}/{total}",
            f"{metrics['anchor_sq']}/{metrics['anchor_gold_sq']}",
            f"{metrics['anchor_share']:.0%}",
            f"{metrics['findings']}({metrics['authoritative']})",
            metrics["leads"], metrics["searches"], metrics["pages"],
            metrics["llm_calls"], metrics["rounds"], metrics["status"]]


def grid(noise_boosts: Sequence[float], scenarios: Optional[Sequence[Dict[str, Any]]] = None
         ) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for scenario in scenarios or SCENARIOS:
        docs = build_docs(scenario)
        for honour_site in (True, False):
            for noise_boost in noise_boosts:
                for planner, arm in ((False, "基线"), (True, "规划器")):
                    metrics = run_arm(scenario, docs, planner,
                                     honour_site=honour_site, noise_boost=noise_boost)
                    rows.append({"scenario": scenario["id"], "honour_site": honour_site,
                                 "noise_boost": noise_boost, "arm": arm, **metrics})
    return rows


def print_grid(rows: List[Dict[str, Any]]) -> None:
    by_id = {scenario["id"]: scenario for scenario in SCENARIOS}
    print(render_row(HEADERS))
    print("-" * 150)
    last = None
    for row in rows:
        key = (row["scenario"], row["honour_site"], row["noise_boost"])
        if last is not None and key[:2] != last[:2]:
            print()
        last = key
        print(render_row(metrics_row(by_id[row["scenario"]], row["honour_site"],
                                     row["noise_boost"], row["arm"], row)))


def print_summary(rows: List[Dict[str, Any]]) -> None:
    """按 (是否遵守 site:, 噪声系数) 汇总各主题的合计：两臂差一眼能看出来。

    锚点子问题数给两个口径：报告 = 流水线按检索步骤归属算的；真实 = 按语料标注算的
    （证据所在页确实是该子问题的锚点页）。定向检索会把目标站上沾一点边的页面带回来
    并记到这个子问题名下，所以报告口径会偏高，结论以真实口径为准。
    """
    print()
    print("== 汇总（各主题合计，共 12 个子问题；锚点子问题 = 至少有一条目录锚点证据的子问题）==")
    print(render_row(("遵守site:", "噪声系数", "臂", "报告覆盖", "锚点子问题(报告)", "锚点子问题(真实)",
                      "关键发现(权威)", "检索", "读页", "模型", "轮")))
    buckets: Dict[tuple, List[Dict[str, Any]]] = {}
    for row in rows:
        buckets.setdefault((row["honour_site"], row["noise_boost"]), []).append(row)
    for (honour_site, noise_boost), group in buckets.items():
        total_sq = sum(r["sub_questions"] for r in group if r["arm"] == "基线")
        for arm in ("基线", "规划器"):
            part = [r for r in group if r["arm"] == arm]

            def total(field: str) -> int:
                return sum(r[field] for r in part)

            def mean(field: str) -> str:
                return f"{sum(r[field] for r in part) / max(1, len(part)):.1f}"
            print(render_row(("是" if honour_site else "否", f"{noise_boost:.2f}", arm,
                              f"{total('reported_covered')}/{total_sq}",
                              f"{total('anchor_sq')}/{total_sq}",
                              f"{total('anchor_gold_sq')}/{total_sq}",
                              f"{total('findings')}({total('authoritative')})",
                              mean("searches"), mean("pages"), mean("llm_calls"),
                              mean("rounds"))))


def print_sweep() -> None:
    print()
    print("== 曲线：有目录锚点证据的子问题数（真实口径，满分 4）随噪声系数变化；引擎遵守 site: ==")
    header = ("场景", "臂") + tuple(f"{boost:.2f}" for boost in SWEEP_BOOSTS)
    widths = (16, 5) + (6,) * len(SWEEP_BOOSTS)
    print(" ".join(_pad(value, width) for value, width in zip(header, widths)).rstrip())
    for scenario in SCENARIOS:
        docs = build_docs(scenario)
        for planner, arm in ((False, "基线"), (True, "规划器")):
            cells: List[Any] = [scenario["label"], arm]
            for boost in SWEEP_BOOSTS:
                metrics = run_arm(scenario, docs, planner, honour_site=True, noise_boost=boost)
                cells.append(f"{metrics['anchor_gold_sq']}/{metrics['sub_questions']}")
            print(" ".join(_pad(value, width) for value, width in zip(cells, widths)).rstrip())


def print_plan() -> None:
    scenario = SCENARIOS[0]
    print()
    print(f"== 规划结果示例：{scenario['topic']} ==")
    for row in plan_overview(scenario["scope"], topic=scenario["topic"],
                             region=scenario["region"], catalog=load_catalog(),
                             taxonomy=load_taxonomy(), config=load_planner_config()):
        text = row["text"]
        print(f"{row['sq_id']} [{row['kind']}] {text}")
        print(f"    领域 {row['domains']}  候选站 {row['hosts']}")
        for step in row["steps"]:
            print(f"    - {step['variant']:<7} {step['query']}")


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="资料收集检索规划器离线对比（合成语料上的机制验证，非效果评测）")
    parser.add_argument("--json", default="", help="结果另存到这个路径")
    parser.add_argument("--show-plan", action="store_true", help="打印第一个主题的规划结果")
    parser.add_argument("--sweep", action="store_true", help="打印噪声系数曲线")
    args = parser.parse_args(argv)

    docs = [doc for scenario in SCENARIOS for doc in build_docs(scenario)]
    check_premises(docs)
    check_gold_docs()

    print("资料收集检索规划器离线对比 —— 合成语料上的机制验证，不是效果评测。")
    print("模拟假设见脚本头注释：词法相关度、噪声系数、引擎是否遵守 site: 都是人写的。")
    print(f"语料：{len(SCENARIOS)} 个主题，{len(docs)} 个页面，"
          f"{sum(len(s['anchors']) for s in SCENARIOS)} 个锚点页。两臂共用同一套模拟与默认预算。")
    if args.show_plan:
        print_plan()
    rows = grid(NOISE_BOOSTS)
    print()
    print_grid(rows)
    print_summary(rows)
    if args.sweep:
        print_sweep()

    if args.json:
        payload = {"meta": {"scenarios": [s["id"] for s in SCENARIOS], "pages": len(docs),
                            "noise_boosts": list(NOISE_BOOSTS), "clock": CLOCK},
                   "rows": rows}
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        print(f"\n已写入 {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
