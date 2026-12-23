# -*- coding: utf-8 -*-
"""资料收集检索规划器测试（research/planner.py 及其在 research/pipeline.py 里的接线）。

分组（组名即 TestXxx 类）：
  1. 配置与规则（TestConfigAndRules，15）：planner.json 与内置默认一致、缺文件/坏 JSON
     回退默认、坏类型逐键回退、枚举外的变体与分型丢弃、三个数值键夹取、返回值是独立
     副本；load_rules 的 planner_enabled 默认关闭、覆盖开启、坏类型回退关闭、未知键丢弃、
     最大功率规则不带开关；规划器关闭时不读策略表；
  2. 分型（TestClassifyKind，7）：五种带线索的分型各一例、无线索 → general、平手按枚举
     顺序、命中多者胜过枚举顺序、空串/None/非字符串不抛、自定义线索表生效、真实策略表里
     的并列组合；
  3. 领域与地域（TestDomainAndRegion，7）：领域表 examples、策略表补充词、多领域按命中数
     排序与同数按领域表顺序、命中不了为空、other 永不出现、taxonomy 畸形不抛、地域判断；
  4. 选站（TestSelectHosts，14）：只选目录锚点、材料类型对口排第一、领域对得多的官方站
     排前、第二位是另一类、同一机构只留一个、不超过上限、目录为空、兜底站、兜底站须是
     目录锚点、非法分型按 general、偏海外时 GLOBAL 站排前、领域对不上不扣分、材料对口
     压过其余加分、域名归一；
  5. 规划步骤（TestPlanQueries，22）：步骤形状、site 变体只用目录锚点、变体序列、首轮
     顺序与 8 步上限、中性检索词的位置与截断、条数上限、补检索轮、全覆盖/全试过为空、
     去重、畸形 scope 不抛、子问题 id、site_broken、无目录降级、脱敏与剥操作符、
     plan_overview，以及两条已知缺陷的复现用例；
  6. 流水线·规划器关闭（TestPipelinePlannerOff，8）：归属修复（两子问题各归各、中性
     检索词不归属、覆盖缺口）、开关关闭与默认逐位一致、检索词清单、读页上限仍是
     max_pages、配额到顶仍摘录已读页（回归）、关闭时不读策略表；
  7. 流水线·规划器开启（TestPipelinePlannerOn，18）：发出的检索词即规划步骤、site 只打
     目录锚点、归属继承、开启全覆盖而关闭留缺口、补检索轮只给未覆盖的子问题、补检索
     只数已核验证据、site 全空/后端不认 site 都能跑完、预算不超、只跑一轮、首轮读页上限
     随"没有锚点候选的子问题"变化、预留额度留给补检索轮、读页顺序、脱敏、混合分型
     不得让规划器整体失效（已知缺陷复现）、规划器异常退回、无目录降级；
  8. 卡片视图（TestResearchCardAttribution，8）：证据/关键发现的子问题归属与向后兼容。

全离线：search_fn / fetch_fn / llm_fn / clock 全部 stub，零网络零 LM；不读 data/ 下的
用户数据（目录、领域表、策略表只读包内 JSON）。

断言从代码实际行为推导。依赖 planner.json / sources.json / taxonomy.json 具体词条的
断言集中在：KIND_TEXTS（各分型的线索词）、TestDomainAndRegion 的"真实表"用例、
TestSelectHosts 里标了"真实目录"的用例，以及流水线场景的"首选站互不相同"前置检查。
"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest import mock
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# 主 venv 是 editable 安装、默认指向另一个目录的源码：把本工作区的 src 放到最前，
# 不带 PYTHONPATH=src 直接跑时，测到的才是这里的代码
sys.path.insert(0, str(ROOT / "src"))

from mylocalai.assistant import tools_research  # noqa: E402
from mylocalai.assistant.skills.research import ResearchSkills  # noqa: E402
from mylocalai.assistant.skills.research import planner  # noqa: E402
from mylocalai.assistant.skills.research import pipeline as research_pipeline  # noqa: E402
from mylocalai.assistant.skills.research.pipeline import (  # noqa: E402
    DEFAULT_RESEARCH_RULES, MAX_POWER_RULES, load_rules)

TOPIC = "2026年杭州余杭区自来水水质争议"
QUESTION = "自来水水质争议的官方通报与检测数据"
BASIS = "自来水水质争议"
REGION = "杭州余杭区"
#: 固定时钟（started_at / finished_at 可逐位比较）
CLOCK = lambda: "2026-11-20T12:00:00+08:00"  # noqa: E731

#: 真实目录 / 领域表 / 策略表（只读包内 JSON）
CATALOG = planner.load_catalog()
TAXONOMY = planner.load_taxonomy()
CFG = planner.load_planner_config()
OFFICIAL_TIER = CFG["official_tier"]
MEDIA_TIER = "权威媒体/辟谣平台"
#: 目录里登记为"不当锚点"的三个站（sources.json anchor=false）
NON_ANCHOR_HOSTS = ("dxy.cn", "guokr.com", "legaldaily.com.cn")

#: 各分型的示例子问题。线索词核对过 planner.json（TestClassifyKind 逐个锁定分型）；
#: 流水线用例靠它们得到想要的分型
KIND_TEXTS = {
    "status": "官方通报说了什么",
    "claim": "网传自来水异味的说法是否属实",
    "guideline": "自来水水质限值是多少",
    "study": "相关调查数据有哪些",
    "mechanism": "为什么自来水会有异味",
    "general": "自来水有异味",
}
#: 默认额度恰好排满首轮用的四个子问题（都带线索词变体）
FOUR_TEXTS = [KIND_TEXTS["status"], KIND_TEXTS["claim"], KIND_TEXTS["guideline"],
              KIND_TEXTS["study"]]
#: 流水线场景的子问题（status / claim / study：当前目录下首选站互不相同）
SCENARIO_TEXTS = [KIND_TEXTS["status"], KIND_TEXTS["claim"], KIND_TEXTS["study"]]
#: 模型另写的中性检索词（不归属任何子问题）
NEUTRAL_QUERY = "自来水 水质 通报"
NEUTRAL_QUERIES = ["自来水 水质 通报", "余杭 供水 公告"]
#: 规划器的默认额度（与 research 规则的默认值一致）
DEFAULT_PLAN_RULES = {"per_question_max_queries": DEFAULT_RESEARCH_RULES["per_question_max_queries"],
                      "max_sub_questions": DEFAULT_RESEARCH_RULES["max_sub_questions"]}

#: 流水线的缺口文字（代码写死的用户可见文案）
GAP_INCOMPLETE = "有子问题没有取得任何证据，覆盖不完整"
GAP_FOLLOWUP = "资料覆盖不足，进行了一轮补充检索（受预算约束）"
GAP_SITE_BROKEN = "检索后端未按 site: 限定返回结果，后续不再发定向检索"
GAP_PLANNER_ERROR = "检索规划器异常"
GAP_PAGE_QUOTA = "读页预算已达上限，部分候选未读取"
GAP_PAGE_RESERVE = "首轮读页数达到上限 {cap}（为补检索轮预留额度），部分候选未读取"


def host_of(value: Any) -> str:
    """域名归一（小写、去尾点、去 www.）；给 URL 时取主机名。独立于 planner._host。"""
    text = str(value or "").strip().lower()
    if "//" in text:
        text = urlsplit(text).hostname or ""
    text = text.rstrip(".")
    return text[4:] if text.startswith("www.") else text


ANCHORS = {host_of(row["domain"]) for row in CATALOG if row.get("anchor")}
TIER_OF = {host_of(row["domain"]): str(row.get("tier") or "") for row in CATALOG}


# ---------------------------------------------------------------------------
# 纯函数侧的小工具
# ---------------------------------------------------------------------------

def catalog_row(domain: str, *, materials: Any = (), tier: str = MEDIA_TIER,
                domains: Any = (), regions: Any = ("CN",), anchor: bool = True) -> Dict[str, Any]:
    """一条信源目录条目（字段与 skills/sources.json 一致）。"""
    return {"source_id": "SRC-" + host_of(domain), "name": domain, "domain": domain,
            "tier": tier, "domains": list(domains), "regions": list(regions),
            "material_types": list(materials), "anchor": anchor}


def wanted_materials(kind: str) -> List[str]:
    """某类子问题要找的材料类型（策略表 kinds.<分型>.material_types）。"""
    return list(CFG["kinds"][kind]["material_types"])


def planner_scope(texts: Any, queries: Any = ()) -> Dict[str, Any]:
    """与流水线 _stage_scope 产出的 scope 同形状（子问题带 SQ 编号）。"""
    return {"sub_questions": [{"sq_id": f"SQ{index}", "text": text}
                              for index, text in enumerate(texts, start=1)],
            "queries": list(queries), "question": QUESTION}


def overview(texts: Any, queries: Any = ()) -> List[Dict[str, Any]]:
    return planner.plan_overview(planner_scope(texts, queries), topic=TOPIC, region=REGION,
                                 catalog=CATALOG, taxonomy=TAXONOMY, config=CFG)


def plan(texts: Any, queries: Any = (), **overrides: Any) -> List[Dict[str, str]]:
    """用真实目录/领域表/策略表 + 主题跑 plan_queries（rules 默认取流水线默认额度）。"""
    options: Dict[str, Any] = {"topic": TOPIC, "region": REGION, "catalog": CATALOG,
                               "taxonomy": TAXONOMY, "config": CFG,
                               "rules": dict(DEFAULT_PLAN_RULES)}
    options.update(overrides)
    return planner.plan_queries(planner_scope(texts, queries), **options)


def kind_hits(text: str, config: Dict[str, Any] = None) -> Dict[str, int]:
    """按策略表重数一遍各分型的线索词命中数（独立于被测实现的重算）。"""
    kinds = (config or CFG)["kinds"]
    body = str(text).strip().lower()
    return {kind: sum(1 for cue in kinds[kind]["cues"] if cue and cue.strip().lower() in body)
            for kind in planner.KINDS}


def tie_texts(config: Dict[str, Any] = None) -> Dict[tuple, str]:
    """在策略表里找"至少两类命中数并列最高"的文本：每对分型各取一条线索词拼起来。"""
    kinds = (config or CFG)["kinds"]
    cue_kinds = [kind for kind in planner.KINDS if kinds[kind]["cues"]]
    found: Dict[tuple, str] = {}
    for left, right in combinations(cue_kinds, 2):
        for cue_left in kinds[left]["cues"]:
            for cue_right in kinds[right]["cues"]:
                text = f"{cue_left} {cue_right}"
                hits = kind_hits(text, config)
                top = max(hits.values())
                if hits[left] == hits[right] == top:
                    found[(left, right)] = text
                    break
            if (left, right) in found:
                break
    return found


def scenario_hosts() -> Dict[str, List[str]]:
    """流水线场景里每个子问题的候选站（按当前目录与策略表选出）。"""
    return {row["sq_id"]: list(row["hosts"]) for row in overview(SCENARIO_TEXTS)}


# ---------------------------------------------------------------------------
# 流水线侧的桩
# ---------------------------------------------------------------------------

def scope_obj(texts: Any, queries: Any = (), region: str = REGION) -> Dict[str, Any]:
    """范围阶段桩的返回（scope_basis 是主题里的逐字片段）。"""
    return {"state": "ok", "scope": QUESTION, "scope_basis": BASIS, "time_window": "2026年",
            "region": region, "sub_questions": [{"text": text} for text in texts],
            "queries": list(queries)}


class Recorder:
    """流水线桩共用的事件记录：按发生顺序记 search / fetch / synthesize。"""

    def __init__(self) -> None:
        self.events: List[tuple] = []

    def add(self, kind: str, value: str = "") -> None:
        self.events.append((kind, value))

    def _by_round(self, kind: str) -> List[List[str]]:
        """synthesize 每轮一次，用它切轮。"""
        rounds: List[List[str]] = []
        current: List[str] = []
        for event_kind, value in self.events:
            if event_kind == kind:
                current.append(value)
            elif event_kind == "synth":
                rounds.append(current)
                current = []
        return rounds

    def queries_by_round(self) -> List[List[str]]:
        return self._by_round("search")

    def fetches_by_round(self) -> List[List[str]]:
        return self._by_round("fetch")


class FakeSearch:
    """很小的假搜索引擎：按 site: 前缀决定返回哪个站的页面。

    `site:<host> …` → 目标站上的一页（fail_hosts 里的站除外）；其余检索词 → 同一个
    未核验的论坛页（同一条 URL，只有第一个检索词能把它带进候选）。noise > 0 时每个
    检索词再多给几个互不相同的未核验主机，用来把读页预算撑满。
    site_results：
      "ok"       正常按 site: 返回；
      "empty"    site: 检索一律零结果；
      "off_host" site: 检索有结果但没有一条在目标站上（后端不认 site:）。
    forum：True = 各检索词返回同一个论坛页；"per_query" = 各自一个未核验主机。
    """
    FORUM = "https://bbs.example/t/1"

    def __init__(self, recorder: Recorder, *, fail_hosts: Any = (), noise: int = 0,
                 site_results: str = "ok", forum: Any = True) -> None:
        self.recorder = recorder
        self.calls: List[str] = []
        self.batches: List[List[Dict[str, str]]] = []
        self.fail_hosts = {host_of(host) for host in fail_hosts}
        self.noise = int(noise)
        self.site_results = site_results
        self.forum = forum
        self.counter = 0

    def __call__(self, query: str, k: int) -> Dict[str, Any]:
        self.calls.append(query)
        self.recorder.add("search", query)
        rows: List[Dict[str, str]] = []
        if query.startswith("site:"):
            host = host_of(query[len("site:"):].split(" ", 1)[0])
            if self.site_results == "off_host":
                self.counter += 1
                rows.append({"url": f"https://forum{self.counter}.example/t/1", "title": "站外结果"})
            elif self.site_results == "ok" and host not in self.fail_hosts:
                self.counter += 1
                rows.append({"url": f"https://{host}/doc/{self.counter}", "title": f"{host} 材料"})
        elif self.forum == "per_query":
            self.counter += 1
            rows.append({"url": f"https://forum{self.counter}.example/t/1", "title": "某论坛帖子"})
        elif self.forum:
            rows.append({"url": self.FORUM, "title": "某论坛帖子"})
        for _ in range(self.noise):
            self.counter += 1
            rows.append({"url": f"https://noise{self.counter}.example/x",
                         "title": f"噪声 {self.counter}"})
        self.batches.append(rows)
        return {"results": list(rows), "degraded": False, "error": ""}


class PagesByQuery:
    """按检索词原文返回固定页面；没登记的检索词零结果。"""

    def __init__(self, recorder: Recorder, pages: Dict[str, str]) -> None:
        self.recorder = recorder
        self.pages = dict(pages)
        self.calls: List[str] = []

    def __call__(self, query: str, k: int) -> Dict[str, Any]:
        self.calls.append(query)
        self.recorder.add("search", query)
        rows = [{"url": self.pages[query], "title": query}] if query in self.pages else []
        return {"results": rows, "degraded": False, "error": ""}


class FakeFetcher:
    """每个 URL 一页；正文 = 一句带编号的话 + 一句结论。

    各页正文互不相同，不会被当作同一篇文章的转载合并成一条证据。
    """

    CONCLUSION = "监测结果显示出厂水各项指标符合标准要求"
    MARK = "已读正文（前4000字）：\n"

    def __init__(self, recorder: Recorder) -> None:
        self.recorder = recorder
        self.urls: List[str] = []

    def __call__(self, url: str, **kwargs: Any) -> Dict[str, Any]:
        self.urls.append(url)
        self.recorder.add("fetch", url)
        tag = len(self.urls)
        return {"status": "ok", "url": url, "final_url": url,
                "domain": (urlsplit(url).hostname or "").lower(),
                "title": f"{host_of(url)} 材料{tag}",
                "text": f"编号{tag}的材料原文内容用以区分不同页面的正文。{self.CONCLUSION}。",
                "content_type": "text/html", "bytes": 80, "hops": [],
                "fetched_at": "2026-11-20T11:00:00+08:00"}


def make_llm(scope: Dict[str, Any], recorder: Recorder, findings: Any = None) -> Any:
    """按契约尾部分阶段：scope / synthesize / 其余是逐页摘录（引文取页正文第一句）。

    findings：综述返回的关键发现各引用哪些证据（默认只引 E1）。
    """
    state = {"synth": 0}

    def _llm(system: str, user: str) -> Any:
        if system.rstrip().endswith("不给数值分。") and '"state"' in system:
            return scope, ""
        if '"key_findings"' in system and system.rstrip().endswith("不得出现真假判定词。"):
            state["synth"] += 1
            recorder.add("synth")
            rows = [{"statement": f"资料{index}称监测结果显示各项指标符合标准要求",
                     "evidence_ids": list(ids)}
                    for index, ids in enumerate(findings or [["E1"]], start=1)]
            return {"key_findings": rows, "leads": [], "timeline": [], "conflicts": [],
                    "analysis": {}, "followups": []}, ""
        body = user.split(FakeFetcher.MARK, 1)[-1]
        quote = body.split("。")[0] + "。"
        return {"items": [{"quote": quote, "summary": "材料内容", "role": "fact"}]}, ""

    return _llm, state


def run_pipeline(texts: Any, queries: Any = (NEUTRAL_QUERY,), *, planner_on: bool,
                 search: Any = None, rules: Dict[str, Any] = None,
                 findings: Any = None) -> SimpleNamespace:
    """用全套 stub 跑一次流水线。rules 传覆盖项；planner_on 决定开关。"""
    recorder = Recorder()
    llm, llm_state = make_llm(scope_obj(texts, queries), recorder, findings)
    search = search if search is not None else FakeSearch(recorder)
    fetcher = FakeFetcher(recorder)
    overrides = dict(rules or {})
    overrides["planner_enabled"] = planner_on
    skills = ResearchSkills(rules=overrides, search_fn=search, fetch_fn=fetcher,
                            llm_fn=llm, clock=CLOCK)
    return SimpleNamespace(out=skills.run(TOPIC), search=search, fetcher=fetcher,
                           recorder=recorder, llm=llm_state, rules=skills.rules)


def statuses(out: Dict[str, Any]) -> Dict[str, str]:
    return {q["sq_id"]: q["status"] for q in out["data"]["sub_questions"]}


def attribution(out: Dict[str, Any]) -> List[tuple]:
    """证据 → (编号, 域名, 归属子问题, 核验方式)。"""
    return [(e["evidence_id"], e["domain"], e["sq_id"], e["verification"])
            for e in out["data"]["evidence"]]


def owns(query: str, text: str) -> bool:
    """这条检索词是不是某个子问题的变体（原文 / 原文+线索词 / site:站 原文）。"""
    if query.startswith("site:"):
        query = query.partition(" ")[2]
    return query == text or query.startswith(text + " ")


# ===========================================================================
# 1. 配置与规则
# ===========================================================================

class TestConfigAndRules(unittest.TestCase):
    """策略表与规则文件的加载、回退，以及规划器开关的默认值。"""

    def setUp(self) -> None:
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.default = planner.DEFAULT_PLANNER_CONFIG

    def write_json(self, payload: Any, name: str = "planner.json") -> Path:
        path = Path(self._tmp.name) / name
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    # -- planner.json / load_planner_config ---------------------------------

    def test_packaged_planner_json_matches_builtin_default(self):
        """planner.json 去掉 _comment 后必须与代码里的内置默认逐键相等（两处口径一致）。"""
        path = Path(planner.__file__).resolve().parent / "planner.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw.pop("_comment", None) is not None, True, "planner.json 应带 _comment")
        self.assertEqual(raw, self.default)

    def test_builtin_default_has_closed_enums(self):
        """内置默认：分型键就是封闭枚举 KINDS，变体序列只含 VARIANTS。"""
        self.assertEqual(set(self.default["kinds"]), set(planner.KINDS))
        self.assertEqual(planner.KINDS[-1], "general")
        self.assertEqual(set(planner.VARIANTS), {"site", "cue", "neutral"})
        for variant in self.default["variant_order"]:
            self.assertIn(variant, planner.VARIANTS)
        for kind, spec in self.default["kinds"].items():
            self.assertEqual(set(spec), {"cues", "query_cues", "material_types", "fallback_hosts"})
            if kind == "general":
                self.assertEqual(spec["cues"], [], "general 是兜底分型，不带线索词")

    def test_missing_or_broken_file_returns_builtin_default(self):
        """策略表缺失 / 不是 JSON / 根节点不是对象 → 内置默认，不抛。"""
        for label, path in (("不存在", Path(self._tmp.name) / "nope.json"),
                            ("不是 JSON", self.write_json("{not json")),
                            ("根节点是数组", self.write_json([1, 2]))):
            with self.subTest(label=label):
                self.assertEqual(planner.load_planner_config(path), self.default)

    def test_bad_types_fall_back_key_by_key(self):
        """每个键单独做类型校验：给坏的值只回退这一个键，其余键照常。"""
        payload = {
            "variant_order": "site cue",            # 不是列表
            "scores": ["material_match"],           # 不是对象
            "site_restricted_max_hosts": "三个",    # 不是数字
            "followup_page_reserve": None,          # 不是数字
            "site_broken_after": {},                # 不是数字
            "official_tier": "",                    # 空串
            "domestic_region_cues": "中国",         # 不是列表
            "kinds": ["status"],                    # 不是对象
            "domain_keywords": ["environment"],     # 不是对象
        }
        self.assertEqual(planner.load_planner_config(self.write_json(payload)), self.default)

    def test_one_bad_key_does_not_drag_down_valid_keys(self):
        """同一份文件里坏键回退、好键生效（不是一坏全回退）。"""
        payload = {"variant_order": "site cue",
                   "official_tier": " 自定义档 ",
                   "scores": {"material_match": 5}}
        loaded = planner.load_planner_config(self.write_json(payload))
        self.assertEqual(loaded["variant_order"], self.default["variant_order"])
        self.assertEqual(loaded["official_tier"], "自定义档")
        self.assertEqual(loaded["scores"], {"material_match": 5, "domain_match": 1,
                                            "official_tier": 1, "region_match": 1})

    def test_invalid_variants_are_dropped(self):
        """variant_order 里枚举外的变体丢弃（含非字符串），保留的变体剥首尾空白。"""
        path = self.write_json({"variant_order": ["site", "bogus", " cue ", 3, None, "", "cue"]})
        self.assertEqual(planner.load_planner_config(path)["variant_order"],
                         ["site", "cue", "cue"])

    def test_all_invalid_variants_fall_back_to_default(self):
        """variant_order 一个合法变体都不剩（或根本不是列表）→ 回退默认序列。"""
        for bad in ([], ["bogus"], ["SITE"], [1, 2], None, {"site": 1}):
            with self.subTest(bad=bad):
                path = self.write_json({"variant_order": bad})
                self.assertEqual(planner.load_planner_config(path)["variant_order"],
                                 self.default["variant_order"])

    def test_unknown_kinds_are_dropped(self):
        """kinds 里枚举外的分型丢弃；合法分型逐字段覆盖，没给的字段回退默认。"""
        payload = {"kinds": {
            "rumor": {"cues": ["网传"], "query_cues": [], "material_types": [],
                      "fallback_hosts": []},
            "status": {"cues": ["自定义线索"], "query_cues": ["问"]},
        }}
        loaded = planner.load_planner_config(self.write_json(payload))
        self.assertEqual(set(loaded["kinds"]), set(planner.KINDS))
        self.assertEqual(loaded["kinds"]["status"],
                         {"cues": ["自定义线索"], "query_cues": ["问"],
                          "material_types": self.default["kinds"]["status"]["material_types"],
                          "fallback_hosts": self.default["kinds"]["status"]["fallback_hosts"]})
        self.assertEqual(loaded["kinds"]["claim"], self.default["kinds"]["claim"])

    def test_kind_field_of_bad_type_falls_back(self):
        """分型字段给了非列表 → 只回退该字段。"""
        path = self.write_json({"kinds": {"status": {"cues": "通报", "query_cues": None}}})
        loaded = planner.load_planner_config(path)
        self.assertEqual(loaded["kinds"]["status"], self.default["kinds"]["status"])

    def test_numeric_knobs_are_clamped(self):
        """三个数值键夹到各自的安全区间；布尔值按坏类型回退默认。"""
        for key, raw_value, expected in (
                ("site_restricted_max_hosts", 0, 1), ("site_restricted_max_hosts", 99, 8),
                ("site_restricted_max_hosts", True, self.default["site_restricted_max_hosts"]),
                ("followup_page_reserve", -5, 0), ("followup_page_reserve", 999, 100),
                ("site_broken_after", 0, 1), ("site_broken_after", 99, 10)):
            with self.subTest(key=key, raw_value=raw_value):
                path = self.write_json({key: raw_value})
                self.assertEqual(planner.load_planner_config(path)[key], expected)

    def test_loaded_config_is_an_independent_copy(self):
        """返回的是新 dict：调用方改它不会动到内置默认。"""
        loaded = planner.load_planner_config(self.write_json({}))
        cues = list(self.default["kinds"]["status"]["cues"])
        loaded["kinds"]["status"]["cues"].append("改坏了")
        loaded["scores"]["material_match"] = 0
        loaded["variant_order"].clear()
        self.assertEqual(self.default["kinds"]["status"]["cues"], cues)
        self.assertEqual(self.default["scores"]["material_match"], 8)
        self.assertEqual(self.default["variant_order"], ["site", "cue", "site", "neutral", "site"])

    # -- rules.json / load_rules -------------------------------------------

    def test_planner_is_disabled_by_default(self):
        """规划器默认关闭：规则默认值、包内 rules.json 都写的是 false。"""
        self.assertIs(load_rules()["planner_enabled"], False)
        self.assertIs(DEFAULT_RESEARCH_RULES["planner_enabled"], False)
        path = Path(research_pipeline.__file__).resolve().parent / "rules.json"
        packaged = json.loads(path.read_text(encoding="utf-8"))
        self.assertIs(packaged["planner_enabled"], False)

    def test_rules_override_turns_planner_on(self):
        """覆盖项 / 规则文件里显式 true 才开启。"""
        self.assertIs(load_rules({"planner_enabled": True})["planner_enabled"], True)
        path = self.write_json({"planner_enabled": True}, name="rules.json")
        self.assertIs(load_rules(path)["planner_enabled"], True)

    def test_non_bool_switch_falls_back_to_disabled(self):
        """开关只认真布尔：字符串 / 数字 / None 一律回退关闭（覆盖项与文件两条路径）。"""
        for bad in ("yes", "true", 1, 0, None, [True]):
            with self.subTest(bad=bad):
                self.assertIs(load_rules({"planner_enabled": bad})["planner_enabled"], False)
        path = self.write_json({"planner_enabled": "yes"}, name="rules.json")
        self.assertIs(load_rules(path)["planner_enabled"], False)

    def test_max_power_rules_leave_the_switch_alone(self):
        """最大功率模式抬的是配额，不带规划器开关：叠加后仍是默认关闭。"""
        self.assertNotIn("planner_enabled", MAX_POWER_RULES)
        self.assertIs(load_rules(dict(MAX_POWER_RULES))["planner_enabled"], False)

    def test_unknown_rule_keys_are_dropped(self):
        """名字不对的键不会碰巧打开规划器。"""
        rules = load_rules({"planner": True, "enable_planner": True, "planner_enabled_x": True})
        self.assertIs(rules["planner_enabled"], False)
        for key in ("planner", "enable_planner", "planner_enabled_x"):
            self.assertNotIn(key, rules)

    # -- 流水线侧 -----------------------------------------------------------

    def test_planner_config_is_read_only_when_enabled(self):
        """开关关闭时流水线不读策略表（不多碰一个文件）；开启时预加载一份。"""
        recorder = Recorder()
        llm, _ = make_llm(scope_obj(SCENARIO_TEXTS), recorder)
        with mock.patch.object(research_pipeline, "load_planner_config",
                               wraps=research_pipeline.load_planner_config) as loader:
            off = ResearchSkills(rules={}, search_fn=FakeSearch(recorder),
                                 fetch_fn=FakeFetcher(recorder), llm_fn=llm, clock=CLOCK)
            self.assertEqual(loader.call_count, 0)
            self.assertIsNone(off._planner_cfg)
            on = ResearchSkills(rules={"planner_enabled": True}, search_fn=FakeSearch(recorder),
                                fetch_fn=FakeFetcher(recorder), llm_fn=llm, clock=CLOCK)
            self.assertEqual(loader.call_count, 1)
        self.assertEqual(on._planner_cfg, self.default)


# ===========================================================================
# 2. 分型
# ===========================================================================

class TestClassifyKind(unittest.TestCase):
    """分型：按策略表线索词命中数取最高，平手按枚举顺序，无线索 → general。"""

    def test_each_cue_bearing_kind_is_recognized(self):
        """五种带线索的分型各能识别（这些文本就是流水线用例用的子问题）。"""
        for kind in ("status", "claim", "guideline", "study", "mechanism"):
            with self.subTest(kind=kind):
                self.assertEqual(planner.classify_kind(KIND_TEXTS[kind], CFG), kind)

    def test_text_without_cues_is_general(self):
        """没有命中任何线索词 → general。"""
        for text in ("自来水有异味", "今天天气不错", "KIND_TEXTS"):
            with self.subTest(text=text):
                self.assertEqual(planner.classify_kind(text, CFG), "general")

    def test_tie_goes_to_earlier_kind_in_enum_order(self):
        """命中数相同时取枚举顺序里靠前的分型（自建线索表，命中数完全可控）。"""
        config = copy.deepcopy(self_config())
        config["kinds"]["status"]["cues"] = ["甲词"]
        config["kinds"]["claim"]["cues"] = ["乙词"]
        config["kinds"]["guideline"]["cues"] = ["丙词"]
        config["kinds"]["study"]["cues"] = ["丁词"]
        config["kinds"]["mechanism"]["cues"] = ["戊词"]
        self.assertEqual(planner.classify_kind("甲词 乙词", config), "status")
        self.assertEqual(planner.classify_kind("乙词 丙词", config), "claim")
        self.assertEqual(planner.classify_kind("丁词 戊词", config), "study")
        self.assertEqual(planner.classify_kind("丙词 甲词 丁词", config), "status")

    def test_more_hits_beat_enum_order(self):
        """命中多的分型胜出，哪怕它排在枚举顺序后面。"""
        config = copy.deepcopy(self_config())
        config["kinds"]["status"]["cues"] = ["甲词"]
        config["kinds"]["mechanism"]["cues"] = ["乙词", "丙词"]
        self.assertEqual(planner.classify_kind("甲词 乙词 丙词", config), "mechanism")

    def test_ties_in_real_table_go_to_earlier_kind(self):
        """真实策略表：构造"两类并列最高"的文本，结果必须是并列者里枚举顺序最靠前的。"""
        ties = tie_texts(CFG)
        self.assertTrue(ties, "策略表里找不到并列命中的线索词组合")
        for (left, right), text in ties.items():
            hits = kind_hits(text, CFG)
            top = max(hits.values())
            tied = [kind for kind in planner.KINDS if hits[kind] == top]
            self.assertGreaterEqual(len(tied), 2)
            with self.subTest(left=left, right=right, text=text):
                self.assertEqual(planner.classify_kind(text, CFG), tied[0])

    def test_empty_or_non_string_is_general_without_raising(self):
        """空串 / 纯空白 / None / 非字符串 → general，不抛。"""
        for text in ("", "   ", "\n\t", None, 123, 4.5, [], {}, b"\xe8\x87\xaa"):
            with self.subTest(text=repr(text)):
                self.assertEqual(planner.classify_kind(text, CFG), "general")

    def test_matching_ignores_case_and_surrounding_space(self):
        """线索词与文本都不分大小写，文本首尾空白不影响。"""
        config = copy.deepcopy(self_config())
        config["kinds"]["study"]["cues"] = ["FAQ"]
        self.assertEqual(planner.classify_kind("  the faq page ", config), "study")


def self_config() -> Dict[str, Any]:
    """内置默认策略的一份副本（分型/领域用例在上面改线索词，不依赖 planner.json）。"""
    return copy.deepcopy(planner.DEFAULT_PLANNER_CONFIG)


# ===========================================================================
# 3. 领域与地域
# ===========================================================================

class TestDomainAndRegion(unittest.TestCase):
    """领域识别（领域表 examples + 策略表补充词）与地域偏好。"""

    TAXONOMY = {"domains": [
        {"id": "alpha", "examples": ["苹果汁"]},
        {"id": "beta", "examples": ["跑步鞋"]},
        {"id": "gamma", "examples": ["雨伞"]},
        {"id": "other", "examples": ["生活常识", "苹果汁"]},
    ]}

    def match(self, text: Any, taxonomy: Any = None, keywords: Any = None) -> List[str]:
        config = {"domain_keywords": keywords or {}}
        return planner.match_domains(text, self.TAXONOMY if taxonomy is None else taxonomy, config)

    def test_examples_in_taxonomy_are_matched(self):
        """领域表 examples 命中 → 该领域 id。"""
        self.assertEqual(self.match("苹果汁 召回"), ["alpha"])

    def test_extra_keywords_in_config_are_matched(self):
        """领域表 examples 没中、策略表补充词中了 → 也能认出来。"""
        self.assertEqual(self.match("果冻 下架", keywords={"alpha": ["果冻"]}), ["alpha"])

    def test_domains_are_ranked_by_hits_then_taxonomy_order(self):
        """命中数降序；同数按领域表顺序。"""
        taxonomy = copy.deepcopy(self.TAXONOMY)
        taxonomy["domains"][0]["examples"] = ["苹果汁"]
        taxonomy["domains"][1]["examples"] = ["跑步鞋", "运动鞋"]
        taxonomy["domains"][2]["examples"] = ["雨伞"]
        ranked = self.match("跑步鞋 运动鞋 苹果汁 雨伞", taxonomy=taxonomy)
        self.assertEqual(ranked, ["beta", "alpha", "gamma"])
        self.assertEqual(self.match("跑步鞋 苹果汁", taxonomy=taxonomy), ["alpha", "beta"])
        self.assertEqual(self.match("雨伞 苹果汁", taxonomy=taxonomy), ["alpha", "gamma"])

    def test_no_hit_returns_empty_list(self):
        """命中不了 → 空列表；空输入也返回空。"""
        self.assertEqual(self.match("完全不相关的话"), [])
        self.assertEqual(self.match(""), [])
        self.assertEqual(self.match(None), [])

    def test_other_domain_never_appears(self):
        """"other" 不是可选领域：它的 examples 命中了也不出现在结果里。"""
        self.assertEqual(self.match("生活常识 苹果汁"), ["alpha"])

    def test_repeated_word_counts_once(self):
        """同一个词在 examples 与补充词里重复登记，只记一次命中。"""
        ranked = self.match("苹果汁", keywords={"alpha": ["苹果汁"], "beta": ["跑步鞋"]})
        self.assertEqual(ranked, ["alpha"])

    def test_malformed_taxonomy_does_not_raise(self):
        """taxonomy 为 None / 缺 domains / 行不是对象 → 当作没有领域，不抛。"""
        for taxonomy in (None, {}, {"domains": None}, {"domains": "alpha"}, {"domains": 7},
                         {"domains": [None, 1, "alpha", {"examples": ["苹果汁"]},
                                      {"id": "", "examples": ["苹果汁"]},
                                      {"id": "  ", "examples": ["苹果汁"]}]}):
            with self.subTest(taxonomy=taxonomy):
                self.assertEqual(self.match("苹果汁", taxonomy=taxonomy), [])
        # 行里 examples 缺失或不是字符串列表：跳过坏词，其余照常
        odd = {"domains": [{"id": "alpha", "examples": None},
                           {"id": "beta", "examples": ["跑步鞋", 3, None, ""]}]}
        self.assertEqual(self.match("跑步鞋", taxonomy=odd), ["beta"])

    def test_real_tables_recognize_the_water_topic(self):
        """真实表：自来水水质主题只认出环境领域（流水线场景的前提）。"""
        text = " ".join([QUESTION, TOPIC, *SCENARIO_TEXTS])
        self.assertEqual(planner.match_domains(text, TAXONOMY, CFG), ["environment"])

    def test_region_defaults_to_domestic(self):
        """地域为空按国内；带省/市/区/县等国内线索的也按国内；明显海外才算偏海外。"""
        for region in ("", None, "   ", "杭州余杭区", "浙江省", "某市", "某县", "某镇",
                       "中国", "国内", "全国", "中国大陆"):
            with self.subTest(region=region):
                self.assertFalse(planner.region_prefers_global(region, CFG))
        for region in ("美国", "日本", "海外", "欧盟总部", "global"):
            with self.subTest(region=region):
                self.assertTrue(planner.region_prefers_global(region, CFG))

    def test_region_cues_come_from_config(self):
        """国内线索词取自策略表 domestic_region_cues。"""
        config = {"domestic_region_cues": ["本地"]}
        self.assertFalse(planner.region_prefers_global("本地新闻", config))
        self.assertTrue(planner.region_prefers_global("外地新闻", config))
        self.assertFalse(planner.region_prefers_global("", config))
        # 线索表为空：非空地域一律算偏海外，空地域仍按国内
        empty = {"domestic_region_cues": []}
        self.assertTrue(planner.region_prefers_global("杭州", empty))
        self.assertFalse(planner.region_prefers_global("", empty))


# ===========================================================================
# 4. 选站
# ===========================================================================

class TestSelectHosts(unittest.TestCase):
    """选站：只在目录锚点里选、只取得正分的，排序与兜底按口径来。"""

    def select(self, kind: str, domains: Any = (), region: str = "", catalog: Any = None,
               config: Dict[str, Any] = None) -> List[str]:
        return planner.select_hosts(kind, domains, region, CATALOG if catalog is None else catalog,
                                    config or CFG)

    def official(self, host: str) -> bool:
        return TIER_OF.get(host) == OFFICIAL_TIER

    # -- 真实目录上的不变量 ---------------------------------------------------

    def test_only_catalog_anchors_are_selected(self):
        """结果全部是目录里 anchor=true 的域名；丁香园 / 果壳 / 法治日报永不出现。"""
        self.assertEqual({host_of(row["domain"]) for row in CATALOG if not row.get("anchor")},
                         set(NON_ANCHOR_HOSTS), "目录里不当锚点的条目变了")
        for kind in planner.KINDS + ("bogus",):
            for domains in ([], ["environment"], ["finance"], ["technology", "international"]):
                for region in ("", "美国"):
                    with self.subTest(kind=kind, domains=domains, region=region):
                        hosts = self.select(kind, domains, region)
                        self.assertTrue(hosts, "真实目录下每类子问题都应选得到站")
                        self.assertTrue(set(hosts) <= ANCHORS, hosts)
                        self.assertFalse(set(hosts) & set(NON_ANCHOR_HOSTS), hosts)
                        self.assertEqual(len(hosts), len(set(hosts)), "同一轮里站不应重复")

    def test_material_matching_sites_fill_the_front(self):
        """排第一的站一定"材料类型对口"；口对的站至少占一个名额。"""
        for kind in planner.KINDS:
            wanted = set(wanted_materials(kind))
            materials = {host_of(row["domain"]): set(row.get("material_types") or [])
                         for row in CATALOG}
            for domains in ([], ["environment"], ["finance"]):
                for region in ("", "美国"):
                    with self.subTest(kind=kind, domains=domains, region=region):
                        hosts = self.select(kind, domains, region)
                        self.assertTrue(materials[hosts[0]] & wanted, hosts)
                        self.assertTrue(any(materials[host] & wanted for host in hosts), hosts)

    def test_second_slot_goes_to_the_other_class_real_catalog(self):
        """第二位是"另一类"：官方权威 ↔ 权威媒体/辟谣平台各留一个名额。"""
        for kind in planner.KINDS:
            for domains in ([], ["environment"], ["finance"]):
                for region in ("", "美国"):
                    with self.subTest(kind=kind, domains=domains, region=region):
                        hosts = self.select(kind, domains, region)
                        self.assertGreaterEqual(len(hosts), 2)
                        self.assertNotEqual(self.official(hosts[0]), self.official(hosts[1]), hosts)

    def test_same_institution_appears_once_real_catalog(self):
        """科技主题下 nvidia 系列最多出现一个（nvidia.com / nvidia.cn / nvidianews）。"""
        for kind in planner.KINDS:
            for region in ("", "美国"):
                with self.subTest(kind=kind, region=region):
                    hosts = self.select(kind, ["technology", "international"], region)
                    nvidia = [host for host in hosts if "nvidia" in host]
                    self.assertLessEqual(len(nvidia), 1, hosts)

    def test_site_count_is_capped_real_catalog(self):
        """站数不超过 site_restricted_max_hosts（默认 3）。"""
        limit = CFG["site_restricted_max_hosts"]
        self.assertEqual(limit, 3)
        for kind in planner.KINDS + ("bogus",):
            for domains in ([], ["environment"], ["finance", "technology", "policy_law"]):
                for region in ("", "美国"):
                    with self.subTest(kind=kind, domains=domains, region=region):
                        self.assertLessEqual(len(self.select(kind, domains, region)), limit)

    def test_finance_status_ranks_samr_before_nhc_real_catalog(self):
        """真实目录：金融主题 + status → samr.gov.cn（登记了 finance）排在 nhc.gov.cn 前。"""
        rows = {host_of(row["domain"]): row for row in CATALOG}
        wanted = set(wanted_materials("status"))
        for host in ("samr.gov.cn", "nhc.gov.cn"):
            self.assertIn(host, ANCHORS)
            self.assertTrue(set(rows[host]["material_types"]) & wanted,
                            f"{host} 不再登记 status 要找的材料，这个用例的前提不成立")
        self.assertIn("finance", rows["samr.gov.cn"]["domains"])
        self.assertNotIn("finance", rows["nhc.gov.cn"]["domains"])
        hosts = self.select("status", ["finance"])
        self.assertLess(hosts.index("samr.gov.cn"), hosts.index("nhc.gov.cn"), hosts)

    # -- 自建目录上的规则 -----------------------------------------------------

    def test_material_matching_host_ranks_first(self):
        """材料类型对口的站排第一（其余条件完全相同）。"""
        for kind in planner.KINDS:
            with self.subTest(kind=kind):
                catalog = [catalog_row("a.example"), catalog_row("b.example")]
                catalog[0]["material_types"] = wanted_materials(kind)[:1]
                self.assertEqual(self.select(kind, catalog=catalog)[0], "a.example")

    def test_material_match_outweighs_all_other_points(self):
        """材料对口压过"领域全中 + 官方档 + 地域对口"的站。"""
        kind = "status"
        catalog = [catalog_row("plain.example", materials=wanted_materials(kind)[:1], regions=()),
                   catalog_row("rich.example", tier=OFFICIAL_TIER,
                               domains=["d1", "d2", "d3", "d4", "d5"])]
        self.assertEqual(self.select(kind, ["d1", "d2", "d3", "d4", "d5"], catalog=catalog),
                         ["plain.example", "rich.example"])

    def test_official_with_more_domain_matches_ranks_first(self):
        """领域对得多的官方站排在前面（同为官方档、同样材料对口）。"""
        kind = "status"
        catalog = [catalog_row("one.example", materials=wanted_materials(kind)[:1],
                               tier=OFFICIAL_TIER, domains=["finance"]),
                   catalog_row("two.example", materials=wanted_materials(kind)[:1],
                               tier=OFFICIAL_TIER, domains=["finance", "technology"]),
                   catalog_row("three.example", materials=wanted_materials(kind)[:1],
                               tier=OFFICIAL_TIER, domains=[])]
        hosts = self.select(kind, ["finance", "technology"], catalog=catalog)
        self.assertEqual(hosts[0], "two.example")
        self.assertLess(hosts.index("one.example"), hosts.index("three.example"))

    def test_domain_mismatch_is_not_penalized(self):
        """领域对不上只是不加分：登记了别的领域的站与没登记领域的站同分，按目录顺序。"""
        kind = "status"
        catalog = [catalog_row("tagged.example", materials=wanted_materials(kind)[:1],
                               domains=["celebrity_entertainment"]),
                   catalog_row("untagged.example", materials=wanted_materials(kind)[:1])]
        self.assertEqual(self.select(kind, ["finance"], catalog=catalog),
                         ["tagged.example", "untagged.example"])

    def test_second_slot_is_best_of_the_other_class(self):
        """得分最高第一；另一类里得分最高的第二（哪怕同类的另一个站得分更高）；其余按得分。"""
        kind = "status"
        catalog = [catalog_row("off-top.example", materials=wanted_materials(kind)[:1],
                               tier=OFFICIAL_TIER),
                   catalog_row("off-next.example", tier=OFFICIAL_TIER),
                   catalog_row("media-low.example"),
                   catalog_row("media-lower.example")]
        hosts = self.select(kind, catalog=catalog)
        self.assertEqual(hosts, ["off-top.example", "media-low.example", "off-next.example"])
        mirrored = [catalog_row("media-top.example", materials=wanted_materials(kind)[:1]),
                    catalog_row("media-next.example"),
                    catalog_row("off-low.example", tier=OFFICIAL_TIER),
                    catalog_row("off-lower.example", tier=OFFICIAL_TIER)]
        self.assertEqual(self.select(kind, catalog=mirrored),
                         ["media-top.example", "off-low.example", "off-lower.example"])

    def test_same_institution_keeps_only_its_first_host(self):
        """同一机构只留排最前的一个：nvidia 三站同分时只占一个名额。"""
        kind = "status"
        catalog = [catalog_row("nvidia.com", materials=wanted_materials(kind)[:1],
                               tier=OFFICIAL_TIER, regions=("GLOBAL",)),
                   catalog_row("nvidianews.nvidia.com", materials=wanted_materials(kind)[:1],
                               tier=OFFICIAL_TIER, regions=("GLOBAL",)),
                   catalog_row("nvidia.cn", materials=wanted_materials(kind)[:1],
                               tier=OFFICIAL_TIER),
                   catalog_row("alpha.example", materials=wanted_materials(kind)[:1])]
        hosts = self.select(kind, catalog=catalog)
        self.assertEqual(hosts, ["nvidia.cn", "alpha.example"])

    def test_result_is_capped_by_site_restricted_max_hosts(self):
        """站数上限取策略表 site_restricted_max_hosts。"""
        kind = "status"
        catalog = [catalog_row(f"h{index}.example", materials=wanted_materials(kind)[:1])
                   for index in range(6)]
        for limit, expected in ((1, 1), (2, 2), (5, 5)):
            with self.subTest(limit=limit):
                config = dict(CFG, site_restricted_max_hosts=limit)
                hosts = planner.select_hosts(kind, [], "", catalog, config)
                self.assertEqual(len(hosts), expected)
        # 坏值按 3 处理，不抛
        config = dict(CFG, site_restricted_max_hosts=None)
        self.assertEqual(len(planner.select_hosts(kind, [], "", catalog, config)), 3)

    def test_empty_catalog_selects_nothing(self):
        """目录为空（或 None）→ 没有可选的站。"""
        self.assertEqual(self.select("status", ["finance"], catalog=[]), [])
        self.assertEqual(self.select("status", ["finance"], catalog=None), [])
        self.assertEqual(self.select("status", catalog=[None, 1, "x"]), [])

    def test_zero_score_falls_back_to_kind_fallback_hosts(self):
        """没有站得正分 → 用该分型的兜底站（按策略表顺序，只留目录锚点）。"""
        kind = "claim"
        fallback = list(CFG["kinds"][kind]["fallback_hosts"])
        self.assertGreaterEqual(len(fallback), 2, "这个用例需要 claim 至少两个兜底站")
        catalog = [catalog_row("misc.example", tier=OFFICIAL_TIER)]
        for host in fallback:
            catalog.append(catalog_row(host, materials=[], domains=[], regions=()))
        self.assertEqual(self.select(kind, catalog=catalog), [host_of(h) for h in fallback])

    def test_fallback_hosts_outside_the_catalog_are_dropped(self):
        """兜底站不是目录锚点 → 丢弃；结果可以为空，不硬凑。"""
        kind = "claim"
        fallback = list(CFG["kinds"][kind]["fallback_hosts"])
        catalog = [catalog_row("misc.example")]
        self.assertEqual(self.select(kind, catalog=catalog), [])
        # 目录里只有第二个兜底站
        only_second = [catalog_row("misc.example"), catalog_row(fallback[1])]
        self.assertEqual(self.select(kind, catalog=only_second), [host_of(fallback[1])])
        # 登记了但 anchor=false 的兜底站也不算目录锚点
        unanchored = [catalog_row(fallback[0], anchor=False)]
        self.assertEqual(self.select(kind, catalog=unanchored), [])

    def test_invalid_kind_is_treated_as_general(self):
        """分型传了枚举外的值（含 None / 空串）→ 按 general 选站。"""
        catalog = [catalog_row("a.example", materials=wanted_materials("status")[:1],
                               tier=OFFICIAL_TIER),
                   catalog_row("n.example", materials=wanted_materials("general")[:1]),
                   catalog_row("o.example", tier=OFFICIAL_TIER)]
        expected = self.select("general", catalog=catalog)
        self.assertTrue(expected)
        for kind in ("bogus", "", None, "Status", "状态"):
            with self.subTest(kind=kind):
                self.assertEqual(self.select(kind, ["finance"], catalog=catalog), expected)

    def test_global_region_prefers_global_sites(self):
        """地域偏海外时 GLOBAL 站排前；国内（含地域为空）时 CN 站排前。"""
        kind = "status"
        catalog = [catalog_row("cn.example", materials=wanted_materials(kind)[:1],
                               regions=("CN",)),
                   catalog_row("world.example", materials=wanted_materials(kind)[:1],
                               regions=("GLOBAL",))]
        self.assertEqual(self.select(kind, region="", catalog=catalog),
                         ["cn.example", "world.example"])
        self.assertEqual(self.select(kind, region="杭州余杭区", catalog=catalog),
                         ["cn.example", "world.example"])
        self.assertEqual(self.select(kind, region="美国", catalog=catalog),
                         ["world.example", "cn.example"])

    def test_global_region_mechanism_puts_who_first_real_catalog(self):
        """真实目录：偏海外 + mechanism → 只登记 GLOBAL 的 who.int 排第一；国内时进不了前三。"""
        rows = {host_of(row["domain"]): row for row in CATALOG}
        self.assertEqual(rows["who.int"]["regions"], ["GLOBAL"])
        self.assertTrue(set(rows["who.int"]["material_types"]) & set(wanted_materials("mechanism")))
        self.assertEqual(self.select("mechanism", region="美国")[0], "who.int")
        self.assertNotIn("who.int", self.select("mechanism", region=""))

    def test_non_anchor_entries_are_ignored(self):
        """得分再高的站只要 anchor=false 就不进候选。"""
        kind = "status"
        catalog = [catalog_row("best.example", materials=wanted_materials(kind)[:1],
                               tier=OFFICIAL_TIER, anchor=False),
                   catalog_row("next.example", materials=wanted_materials(kind)[:1])]
        self.assertEqual(self.select(kind, catalog=catalog), ["next.example"])

    def test_domain_names_are_normalized(self):
        """目录里带 www. / 大小写 / 尾点的域名归一后再比较与输出。"""
        kind = "claim"
        fallback = list(CFG["kinds"][kind]["fallback_hosts"])
        catalog = [catalog_row("misc.example"),
                   catalog_row("WWW." + fallback[0].upper() + ".")]
        self.assertEqual(self.select(kind, catalog=catalog), [host_of(fallback[0])])


# ===========================================================================
# 5. 规划步骤
# ===========================================================================

class TestPlanQueries(unittest.TestCase):
    """造检索词与排预算：变体序列、首轮顺序、补检索轮、条数上限。"""

    def setUp(self) -> None:
        # 够宽的额度：要看完整序列时用
        self.wide = {"rules": {"per_question_max_queries": 5, "max_sub_questions": 4},
                     "budget_left": 99}

    def plan(self, texts: Any, queries: Any = (), **overrides: Any) -> List[Dict[str, str]]:
        options = dict(self.wide)
        options.update(overrides)
        return plan(texts, queries, **options)

    def keys(self, steps: List[Dict[str, str]]) -> List[tuple]:
        return [(step["sq_id"], step["key"]) for step in steps]

    # -- 形状 ---------------------------------------------------------------

    def test_steps_have_exactly_the_documented_keys(self):
        """每步恰有五个键，取值都是字符串；中性步骤不归属子问题。"""
        steps = plan(SCENARIO_TEXTS, NEUTRAL_QUERIES)
        self.assertTrue(steps)
        for step in steps:
            self.assertEqual(set(step), {"sq_id", "query", "variant", "host", "key"})
            for value in step.values():
                self.assertIsInstance(value, str)
            self.assertIn(step["variant"], ("site", "cue", "neutral", "llm"))
            if step["variant"] == "llm":
                self.assertEqual((step["sq_id"], step["host"]), ("", ""))
                self.assertTrue(step["key"].startswith("llm:"), step)
            else:
                self.assertIn(step["sq_id"], {"SQ1", "SQ2", "SQ3"})
                self.assertNotEqual(step["query"], "")

    def test_site_variants_target_catalog_anchors_in_selection_order(self):
        """site 变体 = `site:{锚点域名} {子问题}`：域名在目录锚点内，且按该子问题的选站顺序轮换。"""
        texts = SCENARIO_TEXTS
        hosts = {row["sq_id"]: row["hosts"] for row in overview(texts)}
        steps = self.plan(texts)
        seen_sites = 0
        for step in steps:
            if step["variant"] != "site":
                self.assertEqual(step["host"], "")
                continue
            head, _, rest = step["query"].partition(" ")
            self.assertEqual(head, "site:" + step["host"])
            self.assertIn(step["host"], ANCHORS)
            self.assertEqual(rest, texts[int(step["sq_id"][2:]) - 1])
            index = int(step["key"].split(":")[1])
            self.assertEqual(step["host"], hosts[step["sq_id"]][index])
            seen_sites += 1
        self.assertGreater(seen_sites, 0)

    def test_per_question_variants_expand_variant_order(self):
        """每个子问题的完整变体序列按 variant_order 展开：site 换下一个站、cue 带线索词、neutral 是原文。"""
        rows = overview([KIND_TEXTS["status"]])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        hosts = row["hosts"]
        self.assertEqual(len(hosts), CFG["site_restricted_max_hosts"])
        cues = " ".join(CFG["kinds"]["status"]["query_cues"])
        expected = []
        site_index = 0
        for variant in CFG["variant_order"]:
            if variant == "site":
                expected.append((variant, f"site:{hosts[site_index]} {KIND_TEXTS['status']}"))
                site_index += 1
            elif variant == "cue":
                expected.append((variant, f"{KIND_TEXTS['status']} {cues}"))
            else:
                expected.append((variant, KIND_TEXTS["status"]))
        self.assertEqual([(s["variant"], s["query"]) for s in row["steps"]], expected)

    def test_overview_is_not_truncated_and_lists_hosts(self):
        """plan_overview 给每个子问题一行：分型、领域、候选站、完整变体序列（不受预算截断）。"""
        rows = overview(SCENARIO_TEXTS)
        self.assertEqual([row["sq_id"] for row in rows], ["SQ1", "SQ2", "SQ3"])
        shared_domains = {tuple(row["domains"]) for row in rows}
        self.assertEqual(len(shared_domains), 1, "一次运行的子问题共用同一组领域")
        for row, text in zip(rows, SCENARIO_TEXTS):
            self.assertEqual(row["text"], text)
            self.assertEqual(row["kind"], planner.classify_kind(text, CFG))
            self.assertTrue(row["hosts"])
            self.assertTrue(set(row["hosts"]) <= ANCHORS)
            self.assertEqual([s["variant"] for s in row["steps"]], list(CFG["variant_order"]))
            self.assertEqual(set(row), {"sq_id", "text", "kind", "domains", "hosts", "steps"})

    # -- 首轮顺序与条数 -------------------------------------------------------

    def test_first_wave_then_neutral_queries_then_remaining_variants(self):
        """首轮顺序：各子问题第 1 个变体 → 模型中性检索词 → 其余变体广度优先。"""
        texts = SCENARIO_TEXTS[:2]
        steps = self.plan(texts, [NEUTRAL_QUERY])
        self.assertEqual(self.keys(steps), [
            ("SQ1", "site:0"), ("SQ2", "site:0"),
            ("", "llm:0"),
            ("SQ1", "cue:0"), ("SQ2", "cue:0"),
            ("SQ1", "site:1"), ("SQ2", "site:1"),
            ("SQ1", "neutral:0"), ("SQ2", "neutral:0"),
            ("SQ1", "site:2"), ("SQ2", "site:2"),
        ])
        self.assertEqual(steps[2]["query"], NEUTRAL_QUERY)

    def test_default_rules_fill_first_round_without_neutral_queries(self):
        """默认 4 个子问题 + 默认规则：首轮恰好 8 步（4 个 site + 4 个 cue），不含中性步骤。"""
        steps = plan(FOUR_TEXTS)
        self.assertEqual(len(steps), 8)
        self.assertEqual([step["key"] for step in steps], ["site:0"] * 4 + ["cue:0"] * 4)
        self.assertEqual([step["sq_id"] for step in steps], ["SQ1", "SQ2", "SQ3", "SQ4"] * 2)
        self.assertNotIn("llm", [step["variant"] for step in steps])

    def test_neutral_queries_take_slots_from_the_tail(self):
        """中性检索词占的是尾部名额：默认额度下 2 条中性检索词换来 site×4 + llm×2 + cue×2。"""
        steps = plan(FOUR_TEXTS, NEUTRAL_QUERIES)
        self.assertEqual(len(steps), 8)
        self.assertEqual([step["key"] for step in steps],
                         ["site:0"] * 4 + ["llm:0", "llm:1"] + ["cue:0"] * 2)
        self.assertEqual([step["sq_id"] for step in steps[4:6]], ["", ""])
        self.assertEqual([step["query"] for step in steps[4:6]], NEUTRAL_QUERIES)

    def test_single_variant_per_question_puts_neutral_queries_last(self):
        """每个子问题只有一个变体时，中性检索词自然排在全部子问题变体之后。"""
        config = dict(CFG, variant_order=["neutral"])
        steps = self.plan(SCENARIO_TEXTS, NEUTRAL_QUERIES, config=config)
        self.assertEqual(self.keys(steps), [("SQ1", "neutral:0"), ("SQ2", "neutral:0"),
                                            ("SQ3", "neutral:0"), ("", "llm:0"), ("", "llm:1")])

    def test_neutral_query_equal_to_a_sub_question_is_sent_once(self):
        """与子问题原文相同的中性检索词去重，且不影响子问题自己的变体。"""
        steps = self.plan([KIND_TEXTS["status"]], [KIND_TEXTS["status"], NEUTRAL_QUERY])
        queries = [step["query"] for step in steps]
        self.assertEqual(len(queries), len(set(queries)))
        self.assertEqual(self.keys(steps), [("SQ1", "site:0"), ("", "llm:1"), ("SQ1", "cue:0"),
                                            ("SQ1", "site:1"), ("SQ1", "neutral:0"),
                                            ("SQ1", "site:2")])

    def test_rules_set_the_step_limit(self):
        """条数上限 = per_question_max_queries × max_sub_questions；缺键按默认。"""
        texts = SCENARIO_TEXTS
        for per_question, max_questions, expected in ((1, 4, 4), (2, 4, 8), (3, 2, 6),
                                                      (2, 3, 6), (10, 10, 15)):
            with self.subTest(per_question=per_question, max_questions=max_questions):
                steps = plan(texts, rules={"per_question_max_queries": per_question,
                                           "max_sub_questions": max_questions})
                self.assertEqual(len(steps), expected)
        self.assertEqual(len(plan(texts, rules={})), 8)
        self.assertEqual(len(plan(texts, rules=None)), 8)

    def test_budget_left_truncates_the_plan(self):
        """剩余检索预算截断；0 或负数一条都不发。"""
        full = plan(SCENARIO_TEXTS, NEUTRAL_QUERIES)
        self.assertEqual(len(full), 8)
        for budget, expected in ((3, 3), (1, 1), (9, 8), (0, 0), (-2, 0)):
            with self.subTest(budget=budget):
                steps = plan(SCENARIO_TEXTS, NEUTRAL_QUERIES, budget_left=budget)
                self.assertEqual(steps, full[:expected])

    # -- 补检索轮 -------------------------------------------------------------

    def test_followup_targets_only_uncovered_questions_with_untried_variants(self):
        """补检索轮：只给 evidence_by_sq 为 0 的子问题发没试过的变体。"""
        tried = {sq: {"site:0", "cue:0"} for sq in ("SQ1", "SQ2", "SQ3")}
        tried[""] = {"llm:0"}
        steps = self.plan(SCENARIO_TEXTS, [NEUTRAL_QUERY], tried=tried,
                          evidence_by_sq={"SQ1": 2, "SQ2": 0, "SQ3": 1})
        self.assertEqual(self.keys(steps), [("SQ2", "site:1"), ("SQ2", "neutral:0"),
                                            ("SQ2", "site:2")])

    def test_followup_is_empty_when_every_question_has_evidence(self):
        """全覆盖 → 补检索轮为空。"""
        tried = {"SQ1": {"site:0"}, "SQ2": {"site:0"}, "SQ3": {"site:0"}}
        steps = self.plan(SCENARIO_TEXTS, tried=tried,
                          evidence_by_sq={"SQ1": 1, "SQ2": 1, "SQ3": 1})
        self.assertEqual(steps, [])

    def test_followup_is_empty_when_every_variant_was_tried(self):
        """子问题的变体全部试过 → 补检索轮为空（不再重放）。"""
        tried = {sq: {"site:0", "cue:0", "site:1", "neutral:0", "site:2"}
                 for sq in ("SQ1", "SQ2", "SQ3")}
        tried[""] = {"llm:0"}
        self.assertEqual(self.plan(SCENARIO_TEXTS, [NEUTRAL_QUERY], tried=tried,
                                   evidence_by_sq={}), [])
        # 没传 evidence_by_sq（视为全 0）也一样
        self.assertEqual(self.plan(SCENARIO_TEXTS, [NEUTRAL_QUERY], tried=tried), [])

    def test_followup_still_offers_unsent_neutral_queries(self):
        """首轮被预算截掉的中性检索词，补检索轮仍排在目标子问题第 1 个变体之后补发；发过的不重复。"""
        tried = {"SQ1": {"site:0", "cue:0"}, "SQ2": {"site:0", "cue:0"}}
        steps = self.plan(SCENARIO_TEXTS[:2], NEUTRAL_QUERIES, tried=tried,
                          evidence_by_sq={"SQ2": 1})
        self.assertEqual(self.keys(steps), [
            ("", "llm:0"), ("", "llm:1"), ("SQ1", "site:1"), ("SQ1", "neutral:0"),
            ("SQ1", "site:2")])
        tried[""] = {"llm:0"}
        steps = self.plan(SCENARIO_TEXTS[:2], NEUTRAL_QUERIES, tried=tried, evidence_by_sq={})
        self.assertEqual(self.keys(steps), [
            ("", "llm:1"), ("SQ1", "site:1"), ("SQ2", "site:1"), ("SQ1", "neutral:0"),
            ("SQ2", "neutral:0"), ("SQ1", "site:2"), ("SQ2", "site:2")])

    # -- 去重、畸形输入、开关 ---------------------------------------------------

    def test_duplicate_sub_questions_are_sent_once(self):
        """同一检索词只出现一次：两个文本相同的子问题只剩前一个的步骤。"""
        steps = self.plan([KIND_TEXTS["status"], KIND_TEXTS["status"]],
                          [KIND_TEXTS["status"], NEUTRAL_QUERY])
        queries = [step["query"] for step in steps]
        self.assertEqual(len(queries), len(set(queries)))
        self.assertEqual([step["sq_id"] for step in steps], ["SQ1"] * 5 + [""])

    def test_malformed_scope_degrades_without_raising(self):
        """scope 为 None / 缺 sub_questions / 行不是 dict → 不抛，形状合法。"""
        cases = {
            "scope 为 None": None,
            "空字典": {},
            "sub_questions 为 None": {"sub_questions": None},
            "行是字符串": {"sub_questions": [KIND_TEXTS["status"], KIND_TEXTS["study"]]},
            "行形状混杂": {"sub_questions": [{"text": ""}, {"text": None}, 42, {"nope": "x"},
                                             {"text": "   "}, {"text": KIND_TEXTS["status"]}]},
            "queries 不是列表": {"sub_questions": [], "queries": {"a": 1}},
        }
        for label, scope in cases.items():
            with self.subTest(label=label):
                steps = planner.plan_queries(scope, topic=TOPIC, region=REGION, catalog=CATALOG,
                                             taxonomy=TAXONOMY, config=CFG,
                                             rules=dict(DEFAULT_PLAN_RULES))
                self.assertIsInstance(steps, list)
                for step in steps:
                    self.assertEqual(set(step), {"sq_id", "query", "variant", "host", "key"})
                    self.assertTrue(step["query"])
                    if step["variant"] == "site":
                        self.assertIn(step["host"], ANCHORS)
        # 字符串行按子问题原文处理；空白/非字符串行跳过但占编号
        plain = planner.plan_queries(cases["行是字符串"], topic=TOPIC, region=REGION,
                                     catalog=CATALOG, taxonomy=TAXONOMY, config=CFG,
                                     rules=dict(DEFAULT_PLAN_RULES))
        self.assertEqual([step["sq_id"] for step in plain][:4], ["SQ1", "SQ2", "SQ1", "SQ2"])
        mixed = planner.plan_queries(cases["行形状混杂"], topic=TOPIC, region=REGION,
                                     catalog=CATALOG, taxonomy=TAXONOMY, config=CFG,
                                     rules=dict(DEFAULT_PLAN_RULES))
        self.assertEqual({step["sq_id"] for step in mixed}, {"SQ6"})

    def test_sub_question_ids_keep_given_id_or_fall_back_to_position(self):
        """行里的 sq_id 优先（剥首尾空白），没有就按行号编号。"""
        scope = {"sub_questions": [{"sq_id": " A1 ", "text": KIND_TEXTS["status"]},
                                   {"sq_id": "", "text": KIND_TEXTS["study"]}]}
        steps = planner.plan_queries(scope, topic=TOPIC, region=REGION, catalog=CATALOG,
                                     taxonomy=TAXONOMY, config=CFG, rules=dict(self.wide["rules"]),
                                     budget_left=99)
        self.assertEqual([step["sq_id"] for step in steps][:2], ["A1", "SQ2"])

    def test_site_broken_plans_neutral_then_cue_without_site_variants(self):
        """site_broken=True：不出 site 变体，每个子问题按 [原文, 线索词] 排。"""
        steps = self.plan(SCENARIO_TEXTS[:2], [NEUTRAL_QUERY], site_broken=True)
        self.assertEqual(self.keys(steps), [("SQ1", "neutral:0"), ("SQ2", "neutral:0"),
                                            ("", "llm:0"), ("SQ1", "cue:0"), ("SQ2", "cue:0")])
        self.assertFalse([step for step in steps if step["variant"] == "site" or step["host"]])
        self.assertFalse([step for step in steps if "site:" in step["query"]])

    def test_missing_catalog_or_taxonomy_drops_site_variants(self):
        """目录为空 → 没有可选的站 → 不出 site 变体，退化为线索词/原文变体。"""
        for catalog in ([], None):
            with self.subTest(catalog=catalog):
                steps = self.plan([KIND_TEXTS["status"]], catalog=catalog)
                self.assertEqual([step["variant"] for step in steps], ["cue", "neutral"])
        # 领域表缺失只影响选站排序，site 变体照常
        steps = self.plan([KIND_TEXTS["status"]], taxonomy=None)
        self.assertEqual([step["variant"] for step in steps],
                         ["site", "cue", "site", "neutral", "site"])

    def test_sub_question_text_is_cleaned_before_splicing(self):
        """子问题里的 site:、邮箱、手机号先剥掉才拼接；site: 只由规划器按目录锚点加。"""
        dirty = "site:evil.com 官方通报说了什么 联系 admin@example.com 或 13812345678"
        steps = self.plan([dirty, "site:evil.net", KIND_TEXTS["study"]],
                          ["site:evil.net 自来水 水质"])
        joined = " ".join(step["query"] for step in steps)
        for banned in ("evil.com", "evil.net", "@", "13812345678"):
            self.assertNotIn(banned, joined)
        sites = [step for step in steps if step["variant"] == "site"]
        self.assertTrue(sites)
        for step in sites:
            head, _, rest = step["query"].partition(" ")
            self.assertIn(head[len("site:"):], ANCHORS)
            self.assertEqual(rest, planner.clean_query(dirty))
            self.assertNotEqual(rest, "")
        self.assertEqual([step["sq_id"] for step in sites], ["SQ1"] * 3 + ["SQ3"] * 3)
        self.assertEqual([step["query"] for step in steps if step["variant"] == "llm"],
                         ["自来水 水质"])
        # 清洗后为空的子问题（只剩一个 site:）不出任何检索词
        self.assertNotIn("SQ2", {step["sq_id"] for step in steps})

    def test_default_region_and_topic_are_optional(self):
        """topic / region 缺省也能规划（地域为空按国内）。"""
        steps = planner.plan_queries(planner_scope([KIND_TEXTS["status"]]), catalog=CATALOG,
                                     taxonomy=TAXONOMY, config=CFG, rules=dict(DEFAULT_PLAN_RULES))
        self.assertEqual(len(steps), 2)
        self.assertTrue(steps[0]["query"].startswith("site:"))

    # -- 已知缺陷的复现用例（修好后应转绿） -----------------------------------

    def test_sub_questions_with_unequal_variant_counts_do_not_raise(self):
        """子问题变体条数不同（general 没有线索词变体）时广度优先不能越界。

        现状：depth 取最长的一列，再对每一列取 steps[index]，general 列短一位就
        IndexError；流水线里被 _planner_steps 接住后规划器整体退回普通检索。
        """
        texts = [KIND_TEXTS["general"], KIND_TEXTS["status"]]
        try:
            steps = self.plan(texts, [NEUTRAL_QUERY])
        except IndexError as exc:  # pragma: no cover - 仅在缺陷未修时走到
            self.fail(f"子问题变体条数不同时 plan_queries 越界：{exc}")
        self.assertEqual(self.keys(steps)[:3], [("SQ1", "site:0"), ("SQ2", "site:0"),
                                                ("", "llm:0")])
        self.assertEqual(len(steps), 10, "general 4 步 + status 5 步 + 1 条中性检索词")
        self.assertIn(("SQ1", "site:2"), self.keys(steps), "general 自己的最后一个变体丢了")
        pairs = self.keys(steps)
        self.assertEqual(pairs.index(("SQ1", "site:1")) < pairs.index(("SQ1", "site:2")), True)

    def test_neutral_queries_survive_when_no_sub_question_is_plannable(self):
        """子问题清洗后全空时，模型中性检索词仍要发出（规划器关闭时也是这么发的）。

        现状：追加中性检索词的代码写在广度优先循环体内，depth=0 时一次都不执行。
        """
        steps = plan(["site:evil.com"], [NEUTRAL_QUERY])
        self.assertEqual([(step["sq_id"], step["variant"], step["query"]) for step in steps],
                         [("", "llm", NEUTRAL_QUERY)])
        steps = plan([], [NEUTRAL_QUERY])
        self.assertEqual([step["query"] for step in steps], [NEUTRAL_QUERY])


# ===========================================================================
# 6. 流水线·规划器关闭
# ===========================================================================

class TestPipelinePlannerOff(unittest.TestCase):
    """规划器关闭：检索词不变，证据按"发现它的检索步骤"归属到子问题。"""

    def test_two_sub_questions_are_attributed_to_their_own_search(self):
        """两个子问题由各自的检索词搜到不同的锚点页 → 都 covered，计数与归属正确，没有覆盖缺口。"""
        status, guideline = KIND_TEXTS["status"], KIND_TEXTS["guideline"]
        recorder = Recorder()
        search = PagesByQuery(recorder, {status: "https://www.nhc.gov.cn/yq/1",
                                         guideline: "https://www.samr.gov.cn/xj/2"})
        run = run_pipeline([status, guideline], planner_on=False, search=search,
                           findings=[["E1"], ["E2"]])
        out = run.out
        questions = {q["sq_id"]: q for q in out["data"]["sub_questions"]}
        self.assertEqual(questions["SQ1"], {"sq_id": "SQ1", "text": status, "status": "covered",
                                            "evidence_count": 1})
        self.assertEqual(questions["SQ2"], {"sq_id": "SQ2", "text": guideline,
                                            "status": "covered", "evidence_count": 1})
        self.assertEqual(attribution(out), [("E1", "nhc.gov.cn", "SQ1", "catalog_anchor"),
                                            ("E2", "samr.gov.cn", "SQ2", "catalog_anchor")])
        self.assertEqual(out["status"], "completed")
        self.assertNotIn(GAP_INCOMPLETE, out["gaps"])

    def test_evidence_found_only_by_neutral_query_is_unattributed(self):
        """只被模型中性检索词搜到的证据 sq_id 为空：不计入任何子问题，子问题保持 no_evidence。"""
        recorder = Recorder()
        search = PagesByQuery(recorder, {NEUTRAL_QUERY: "https://www.nhc.gov.cn/yq/1"})
        run = run_pipeline([KIND_TEXTS["status"], KIND_TEXTS["guideline"]], [NEUTRAL_QUERY],
                           planner_on=False, search=search, rules={"max_followup_rounds": 0})
        out = run.out
        self.assertEqual(attribution(out), [("E1", "nhc.gov.cn", "", "catalog_anchor")])
        self.assertEqual(statuses(out), {"SQ1": "no_evidence", "SQ2": "no_evidence"})
        self.assertEqual([q["evidence_count"] for q in out["data"]["sub_questions"]], [0, 0])
        self.assertIn(GAP_INCOMPLETE, out["gaps"])

    def test_switch_off_is_identical_to_default(self):
        """rules={"planner_enabled": False} 与 rules={} 的整个运行结果逐位一致。"""
        base = run_pipeline(SCENARIO_TEXTS, planner_on=False, rules={})
        explicit = run_pipeline(SCENARIO_TEXTS, planner_on=False, rules={"planner_enabled": False})
        self.assertEqual(json.dumps(base.out, ensure_ascii=False, sort_keys=True),
                         json.dumps(explicit.out, ensure_ascii=False, sort_keys=True))
        self.assertIs(base.rules["planner_enabled"], False)

    def test_queries_are_sub_question_texts_then_neutral_queries(self):
        """关闭时发给 search_fn 的检索词 = 子问题原文们 + 模型中性检索词，且不含 site:。"""
        run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=False,
                           rules={"max_followup_rounds": 0})
        self.assertEqual(run.search.calls, SCENARIO_TEXTS + [NEUTRAL_QUERY])
        self.assertEqual(run.recorder.queries_by_round(), [SCENARIO_TEXTS + [NEUTRAL_QUERY]])
        for query in run.search.calls:
            self.assertNotIn("site:", query)

    def test_page_cap_stays_at_max_pages_when_switched_off(self):
        """关闭时读页上限仍是 max_pages：不留额度，触顶仍记"读页预算已达上限"缺口。"""
        max_pages = DEFAULT_RESEARCH_RULES["max_pages"]
        run = run_pipeline(SCENARIO_TEXTS, planner_on=False,
                           search=FakeSearch(Recorder(), noise=3), rules={"max_followup_rounds": 0})
        out = run.out
        self.assertEqual(len(run.recorder.fetches_by_round()), 1)
        self.assertEqual(len(run.recorder.fetches_by_round()[0]), max_pages)
        self.assertEqual(len(run.fetcher.urls), max_pages)
        self.assertEqual(out["audit"]["pages"], max_pages)
        self.assertNotIn("首轮读页数达到上限", "".join(out["gaps"]))

    def test_page_quota_hit_still_extracts_the_pages_it_read(self):
        """配额到顶不再提前中止（回归）：每个检索词返回 4 个不同主机 → 读满 max_pages 页，
        读过的页全部出证据，状态是 budget_exhausted。规划器开/关两条路径都适用。"""
        max_pages = DEFAULT_RESEARCH_RULES["max_pages"]
        for planner_on in (False, True):
            with self.subTest(planner_on=planner_on):
                run = run_pipeline(SCENARIO_TEXTS, planner_on=planner_on,
                                   search=FakeSearch(Recorder(), noise=3))
                out = run.out
                self.assertEqual(out["status"], "budget_exhausted")
                self.assertGreater(len(out["data"]["evidence"]), 0, "读过的页一条证据都没出")
                self.assertEqual(len(out["data"]["evidence"]), max_pages)
                self.assertEqual(len(run.fetcher.urls), max_pages)
                self.assertIn(GAP_PAGE_QUOTA, out["gaps"])
                self.assertTrue(out["gaps"][0].startswith("预算/死线到顶提前停止"), out["gaps"])
                self.assertEqual(out["audit"]["pages"], max_pages)

    def test_page_reserve_is_not_applied_when_switched_off(self):
        """关闭时即使有子问题只搜到未核验的页，首轮也读满 max_pages（不预留）。"""
        max_pages = DEFAULT_RESEARCH_RULES["max_pages"]
        run = run_pipeline(SCENARIO_TEXTS, planner_on=False,
                           search=FakeSearch(Recorder(), noise=3, fail_hosts=list(ANCHORS)[:0]))
        self.assertEqual(len(run.recorder.fetches_by_round()[0]), max_pages)

    def test_report_lists_per_sub_question_evidence_counts(self):
        """报告逐条列出子问题的证据数（归属修复要能在简报里看到）。"""
        status, guideline = KIND_TEXTS["status"], KIND_TEXTS["guideline"]
        recorder = Recorder()
        search = PagesByQuery(recorder, {status: "https://www.nhc.gov.cn/yq/1",
                                         guideline: "https://www.samr.gov.cn/xj/2"})
        run = run_pipeline([status, guideline], planner_on=False, search=search,
                           findings=[["E1"], ["E2"]])
        report = run.out["report"]
        self.assertIn(f"SQ1 {status}（证据 1 条）", report)
        self.assertIn(f"SQ2 {guideline}（证据 1 条）", report)


# ===========================================================================
# 7. 流水线·规划器开启
# ===========================================================================

class TestPipelinePlannerOn(unittest.TestCase):
    """规划器开启：检索词由规划器给出，覆盖、补检索、读页都按子问题分配。"""

    def assert_scenario_precondition(self) -> Dict[str, List[str]]:
        """场景前提：各子问题首选站互不相同（依赖当前目录与策略表，变了就明确报出来）。"""
        hosts = scenario_hosts()
        first = [hosts[f"SQ{index}"][0] for index in (1, 2, 3)]
        self.assertEqual(len(set(first)), 3, f"场景前提不成立——首选站有重复：{first}")
        return hosts

    # -- 检索词与归属 ---------------------------------------------------------

    def test_pipeline_sends_exactly_the_planned_steps(self):
        """单轮就全覆盖时，流水线实际发出的检索词 = 规划器给的首轮步骤（顺序、条数都不变）。"""
        run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=True)
        planned = plan(SCENARIO_TEXTS, [NEUTRAL_QUERY],
                       budget_left=DEFAULT_RESEARCH_RULES["max_searches"])
        self.assertEqual(run.search.calls, [step["query"] for step in planned])
        self.assertEqual(len(run.recorder.queries_by_round()), 1, "三个子问题都有锚点证据，不该补检索")
        self.assertNotIn(GAP_FOLLOWUP, run.out["gaps"])

    def test_site_queries_only_target_catalog_anchors(self):
        """发出的检索词里有 site: 开头的，每个 site 变体的主机都在目录锚点内。"""
        run = run_pipeline(FOUR_TEXTS, planner_on=True)
        sites = [query for query in run.search.calls if query.startswith("site:")]
        self.assertTrue(sites)
        for query in sites:
            head, _, rest = query.partition(" ")
            self.assertIn(head[len("site:"):], ANCHORS, query)
            self.assertIn(rest, FOUR_TEXTS, query)

    def test_evidence_inherits_the_sub_question_of_its_step(self):
        """site 变体搜到的锚点页归属到对应子问题；中性检索词搜到的不归属。"""
        run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=True)
        out = run.out
        self.assertEqual(statuses(out), {"SQ1": "covered", "SQ2": "covered", "SQ3": "covered"})
        rows = attribution(out)
        self.assertEqual(rows[:3], [("E1", self.assert_scenario_precondition()["SQ1"][0], "SQ1", "catalog_anchor"),
                                    ("E2", self.assert_scenario_precondition()["SQ2"][0], "SQ2", "catalog_anchor"),
                                    ("E3", self.assert_scenario_precondition()["SQ3"][0], "SQ3", "catalog_anchor")])
        self.assertEqual(rows[3][:3], ("E4", "bbs.example", ""))
        self.assertEqual([(e["evidence_id"], e["sq_id"]) for e in out["data"]["evidence"]][:4],
                         [("E1", "SQ1"), ("E2", "SQ2"), ("E3", "SQ3"), ("E4", "")])

    def test_planner_covers_every_sub_question_where_baseline_leaves_gaps(self):
        """同一个假引擎：关闭时至少一个子问题 no_evidence；开启后全部 covered。"""
        baseline = run_pipeline(SCENARIO_TEXTS, planner_on=False)
        self.assertIn("no_evidence", statuses(baseline.out).values())
        self.assertIn(GAP_INCOMPLETE, baseline.out["gaps"])
        planned = run_pipeline(SCENARIO_TEXTS, planner_on=True)
        self.assertEqual(set(statuses(planned.out).values()), {"covered"})
        self.assertNotIn(GAP_INCOMPLETE, planned.out["gaps"])
        self.assertEqual(planned.out["status"], "completed")

    # -- 补检索轮 -------------------------------------------------------------

    def test_followup_round_only_queries_the_uncovered_sub_question(self):
        """补检索轮只给未覆盖的子问题发新检索词：不与第一轮重复，且都是它的变体。"""
        hosts = self.assert_scenario_precondition()
        texts = SCENARIO_TEXTS
        run = run_pipeline(texts, [NEUTRAL_QUERY], planner_on=True,
                           search=FakeSearch(Recorder(), fail_hosts=hosts["SQ3"][:1]))
        first, second = run.recorder.queries_by_round()
        self.assertEqual(len(first), 8)
        self.assertTrue(second, "SQ3 首轮没搜到页，应有一轮补检索")
        self.assertIn(GAP_FOLLOWUP, run.out["gaps"])
        self.assertFalse(set(first) & set(second), "补检索轮重发了第一轮的检索词")
        for query in second:
            self.assertFalse(query.startswith("site:") and query.partition(" ")[2] != texts[2],
                             f"补检索轮发了别的子问题的定向检索：{query}")
            self.assertTrue(owns(query, texts[2]), f"补检索轮发了不属于 SQ3 的检索词：{query}")
        # 其余子问题首轮就已覆盖：第二轮没有它们的任何检索词
        self.assertFalse([query for query in second if owns(query, texts[0]) or owns(query, texts[1])])
        self.assertTrue(statuses(run.out)["SQ3"] == "covered")
        verified = [e for e in run.out["data"]["evidence"] if e["sq_id"] == "SQ3"]
        self.assertEqual([e["verification"] for e in verified], ["catalog_anchor"])

    def test_followup_is_triggered_by_missing_verified_evidence(self):
        """补检索只数已核验证据：子问题已有未核验证据（evidence_count>0）但仍缺锚点页 → 照样补。"""
        self.assert_scenario_precondition()
        hosts = scenario_hosts()
        run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=True,
                           search=FakeSearch(Recorder(), fail_hosts=hosts["SQ3"][:1],
                                             forum="per_query"))
        first, second = run.recorder.queries_by_round()
        self.assertEqual(len(second), 2, "默认预算下补检索轮只剩 2 次检索")
        self.assertTrue(all(owns(query, SCENARIO_TEXTS[2]) for query in second), second)
        rows = [e for e in run.out["data"]["evidence"] if e["sq_id"] == "SQ3"]
        self.assertEqual([e["verification"] for e in rows], ["unverified", "catalog_anchor"])
        questions = {q["sq_id"]: q for q in run.out["data"]["sub_questions"]}
        self.assertEqual(questions["SQ3"]["status"], "covered")
        self.assertEqual(questions["SQ3"]["evidence_count"], 2, "输出口径仍数全部证据")

    def test_single_round_when_max_followup_rounds_is_zero(self):
        """max_followup_rounds=0：只跑一轮，不抛。"""
        hosts = self.assert_scenario_precondition()
        run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=True,
                           search=FakeSearch(Recorder(), fail_hosts=hosts["SQ3"][:1]),
                           rules={"max_followup_rounds": 0})
        self.assertEqual(len(run.recorder.queries_by_round()), 1)
        self.assertEqual(len(run.search.calls), 8)
        self.assertEqual(run.llm["synth"], 1)
        self.assertNotIn(GAP_FOLLOWUP, run.out["gaps"])
        self.assertNotEqual(run.out["status"], "failed")
        self.assertEqual(statuses(run.out)["SQ3"], "no_evidence")

    # -- 后端不听话 -----------------------------------------------------------

    def test_site_queries_returning_nothing_still_complete(self):
        """site: 检索全部零结果 → 仍能跑完（状态不是 failed）。"""
        run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=True,
                           search=FakeSearch(Recorder(), site_results="empty"))
        out = run.out
        self.assertNotEqual(out["status"], "failed")
        self.assertEqual(out["audit"]["searches"], DEFAULT_RESEARCH_RULES["max_searches"])
        self.assertEqual(set(statuses(out).values()), {"no_evidence"})
        self.assertFalse(out["data"]["evidence"])
        self.assertNotIn(GAP_SITE_BROKEN, out["gaps"], "零结果是合法空结果，不算后端不认 site:")

    def test_engine_ignoring_site_operator_is_detected_and_bypassed(self):
        """后端不认 site:（有结果但不在目标站上）：累计 site_broken_after 次后不再发定向检索，
        本轮剩余步骤改为"子问题原文优先"，且不抛、能跑完。"""
        run = run_pipeline(FOUR_TEXTS, [NEUTRAL_QUERY], planner_on=True,
                           search=FakeSearch(Recorder(), site_results="off_host"),
                           rules={"max_followup_rounds": 0})
        calls = run.search.calls
        after = CFG["site_broken_after"]
        sites = [query for query in calls if query.startswith("site:")]
        self.assertEqual(sites, calls[:after], "判定后不应再发任何定向检索")
        self.assertEqual(calls[after:after + len(FOUR_TEXTS)], FOUR_TEXTS)
        self.assertEqual(calls[after + len(FOUR_TEXTS)], NEUTRAL_QUERY)
        self.assertIn(GAP_SITE_BROKEN, run.out["gaps"])
        self.assertNotIn(GAP_PLANNER_ERROR, "".join(run.out["gaps"]))
        self.assertNotEqual(run.out["status"], "failed")
        self.assertLessEqual(len(calls), DEFAULT_RESEARCH_RULES["max_searches"])
        self.assertEqual(run.out["audit"]["searches"], DEFAULT_RESEARCH_RULES["max_searches"])

    # -- 预算与读页分配 -------------------------------------------------------

    def test_search_and_page_counts_stay_within_budget(self):
        """开启时检索次数 ≤ max_searches、读页 ≤ max_pages（默认预算与收紧后的预算都成立）。"""
        hosts = self.assert_scenario_precondition()
        for rules in ({}, {"max_searches": 3, "max_pages": 2}):
            with self.subTest(rules=rules):
                run = run_pipeline(FOUR_TEXTS, planner_on=True,
                                   search=FakeSearch(Recorder(), noise=2,
                                                     fail_hosts=hosts["SQ4"][:1] if False else ()),
                                   rules=rules)
                self.assertLessEqual(run.out["audit"]["searches"], run.rules["max_searches"])
                self.assertLessEqual(len(run.fetcher.urls), run.rules["max_pages"])
                self.assertLessEqual(run.out["audit"]["pages"], run.rules["max_pages"])
                self.assertLessEqual(run.out["audit"]["llm_calls"], run.rules["max_llm_calls"])

    def test_first_round_page_cap_depends_on_questions_without_anchor_candidates(self):
        """首轮 fetch 上限 = max_pages − min(没有锚点候选的子问题数, followup_page_reserve,
        max_pages//2)；没这类子问题时不预留（上限就是 max_pages）。"""
        max_pages = DEFAULT_RESEARCH_RULES["max_pages"]
        reserve = CFG["followup_page_reserve"]
        hosts = self.assert_scenario_precondition()
        for at_risk in range(4):
            with self.subTest(at_risk=at_risk):
                failing = [hosts[f"SQ{index}"][0] for index in range(3 - at_risk + 1, 4)]
                run = run_pipeline(SCENARIO_TEXTS, planner_on=True,
                                   search=FakeSearch(Recorder(), fail_hosts=failing, noise=2))
                rounds = run.recorder.fetches_by_round()
                expected = max_pages if at_risk == 0 else max(
                    1, max_pages - min(reserve, at_risk, max_pages // 2))
                self.assertEqual(len(rounds[0]), expected)
                reserve_gaps = [g for g in run.out["gaps"] if g.startswith("首轮读页数达到上限")]
                if at_risk == 0:
                    self.assertEqual(reserve_gaps, [])
                    self.assertIn(GAP_PAGE_QUOTA, run.out["gaps"])
                else:
                    self.assertEqual(reserve_gaps, [GAP_PAGE_RESERVE.format(cap=expected)])
                self.assertLessEqual(len(run.fetcher.urls), max_pages)
                self.assertEqual(run.out["audit"]["pages"], len(run.fetcher.urls))

    def test_page_reserve_is_left_for_the_followup_round(self):
        """预留的读页额度留给补检索轮：首轮停在上限并撤掉未读候选，补检索轮仍能读到锚点页。"""
        max_pages = DEFAULT_RESEARCH_RULES["max_pages"]
        hosts = self.assert_scenario_precondition()
        run = run_pipeline(SCENARIO_TEXTS, planner_on=True,
                           search=FakeSearch(Recorder(), fail_hosts=hosts["SQ3"][:1], noise=2))
        first, second = run.recorder.fetches_by_round()
        cap = max_pages - 1
        self.assertEqual(len(first), cap)
        self.assertIn(GAP_PAGE_RESERVE.format(cap=cap), run.out["gaps"])
        # 撤掉未读候选：第二轮只补一页，总额度不超；首轮没读到的候选不进来源清单
        self.assertEqual(len(second), 1)
        self.assertIn(host_of(second[0]), ANCHORS)
        self.assertEqual(len(run.fetcher.urls), cap + 1)
        fetched = set(run.fetcher.urls)
        unread = [row["url"] for batch in run.search.batches[:len(first_queries(run))]
                  for row in batch if row["url"] not in fetched]
        self.assertTrue(unread, "场景里应有首轮没读到的候选")
        listed = {host_of(source["domain"]) for source in run.out["data"]["sources"]}
        for url in unread:
            self.assertNotIn(host_of(url), listed, "首轮没读到的候选没有从来源清单撤掉")
        # 预留起了作用：缺锚点页的子问题在补检索轮拿到了目录锚点证据
        rows = [e for e in run.out["data"]["evidence"] if e["sq_id"] == "SQ3"]
        self.assertEqual([e["verification"] for e in rows][-1], "catalog_anchor")
        self.assertEqual(statuses(run.out)["SQ3"], "covered")

    def test_read_order_gives_each_group_a_first_page_before_second_pages(self):
        """读页顺序：先按原口径排，再按"子问题分组内的名次"稳定排序——每组的第一页都先于
        任何组的第二页。"""
        recorder = Recorder()
        search = FakeSearch(recorder, noise=1)
        run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=True, search=search)
        first_round = run.recorder.queries_by_round()[0]
        group_of: Dict[str, str] = {}
        for query, batch in zip(first_round, search.batches):
            for row in batch:
                group_of.setdefault(host_of(row["url"]), owns_group(query, SCENARIO_TEXTS))
        fetched = [group_of[host_of(url)] for url in run.recorder.fetches_by_round()[0]]
        ranks: Dict[str, int] = {}
        sequence = []
        for group in fetched:
            sequence.append(ranks.get(group, 0))
            ranks[group] = ranks.get(group, 0) + 1
        self.assertEqual(sequence, sorted(sequence), f"读页没有按组内名次排：{fetched}")
        sizes = {group: fetched.count(group) for group in set(fetched)}
        self.assertGreaterEqual(len(sizes), 3)
        self.assertGreaterEqual(sum(1 for size in sizes.values() if size >= 2), 2,
                                f"场景里要有多个组读到第二页才有区分度：{fetched}")
        self.assertEqual(sequence[0], 0)

    def test_followup_round_reads_only_the_best_page_of_each_group(self):
        """补检索轮每个子问题只读排最前的一页。"""
        hosts = self.assert_scenario_precondition()
        run = run_pipeline(SCENARIO_TEXTS, planner_on=True,
                           search=FakeSearch(Recorder(), fail_hosts=hosts["SQ3"][:1], noise=2))
        first, second = run.recorder.fetches_by_round()
        self.assertEqual(len(second), 1, f"补检索轮读了 {len(second)} 页：{second}")
        self.assertIn(host_of(second[0]), ANCHORS)
        self.assertTrue(hosts["SQ3"][1] in host_of(second[0]))

    # -- 脱敏与降级 -----------------------------------------------------------

    def test_queries_are_cleaned_before_search(self):
        """开启时子问题里的 site:、邮箱、手机号同样带不进检索词；site: 只打目录锚点。"""
        texts = ["site:evil.com 官方通报说了什么 联系 admin@example.com",
                 "相关调查数据有哪些 咨询 13812345678"]
        run = run_pipeline(texts, ["site:evil.net 自来水 水质"], planner_on=True)
        joined = " ".join(run.search.calls)
        for banned in ("evil.com", "evil.net", "@", "13812345678"):
            self.assertNotIn(banned, joined)
        for query in run.search.calls:
            if query.startswith("site:"):
                self.assertIn(query.partition(" ")[0][len("site:"):], ANCHORS, query)

    def test_missing_catalog_degrades_to_no_site_queries(self):
        """目录缺失 → 没有可选的站 → 不发 site 变体，照常跑完。"""
        with mock.patch.object(research_pipeline, "load_catalog", lambda: []):
            run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=True,
                               rules={"max_followup_rounds": 0})
        self.assertFalse([query for query in run.search.calls if query.startswith("site:")])
        self.assertNotIn(GAP_PLANNER_ERROR, "".join(run.out["gaps"]))
        self.assertEqual(run.search.calls[:len(SCENARIO_TEXTS)],
                         [f"{text} {' '.join(CFG['kinds'][kind]['query_cues'])}"
                          for text, kind in zip(SCENARIO_TEXTS, ("status", "claim", "study"))])

    def test_planner_failure_falls_back_to_plain_queries_with_a_gap(self):
        """规划器自身出错不拖垮收集：记一条缺口，退回"子问题原文 + 中性检索词"。"""
        with mock.patch.object(research_pipeline, "plan_queries",
                               side_effect=RuntimeError("boom")):
            run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=True,
                               rules={"max_followup_rounds": 0})
        self.assertTrue(any(GAP_PLANNER_ERROR + "（RuntimeError）" in gap for gap in run.out["gaps"]),
                        run.out["gaps"])
        self.assertEqual(run.search.calls, SCENARIO_TEXTS + [NEUTRAL_QUERY])
        self.assertNotEqual(run.out["status"], "failed")

    # -- 已知缺陷的复现用例（修好后应转绿） -----------------------------------

    def test_mixed_kinds_do_not_silently_disable_the_planner(self):
        """子问题里有一条没带线索词（general）时规划器仍要生效。

        现状：plan_queries 广度优先越界抛 IndexError，被 _planner_steps 接住后整次运行
        退回普通检索（不出任何 site: 检索词），只留一条"检索规划器异常"缺口。
        """
        texts = [KIND_TEXTS["general"], KIND_TEXTS["status"]]
        run = run_pipeline(texts, [NEUTRAL_QUERY], planner_on=True,
                           rules={"max_followup_rounds": 0})
        self.assertFalse([gap for gap in run.out["gaps"] if GAP_PLANNER_ERROR in gap], run.out["gaps"])
        self.assertTrue([query for query in run.search.calls if query.startswith("site:")],
                        "混合分型时没有发出任何 site: 检索词")
        self.assertEqual(run.search.calls[:2], [f"site:{host} {texts[0]}" for host in
                                                overview(texts)[0]["hosts"][:1]] +
                         [f"site:{host} {texts[1]}" for host in overview(texts)[1]["hosts"][:1]])


def owns_group(query: str, texts: List[str]) -> str:
    """检索词属于哪个子问题（site:/线索词/原文变体），中性检索词不归属。"""
    for index, text in enumerate(texts, start=1):
        if owns(query, text):
            return f"SQ{index}"
    return ""


def first_queries(run: SimpleNamespace) -> List[str]:
    return run.recorder.queries_by_round()[0]


# ===========================================================================
# 8. 卡片视图
# ===========================================================================

def evidence_row(evidence_id: str, **fields: Any) -> Dict[str, Any]:
    """一条流水线证据（契约 §4.3；默认不带任何归属字段）。"""
    row = {"evidence_id": evidence_id, "source_id": "SRC-x", "name": "某来源",
           "domain": "x.example", "tier": "官方权威", "source_kind": "government",
           "authority_class": "official", "verification": "catalog_anchor",
           "title": "标题", "url": "https://x.example/1", "quote": "引文",
           "quote_span": {"start": 0, "end": 2}, "published_at": None,
           "fetched_at": "2026-11-20T11:00:00+08:00", "role": "fact", "limitations": []}
    row.update(fields)
    return row


def card_result(*, sub_questions: Any = (), evidence: Any = (), findings: Any = ()) -> Dict[str, Any]:
    """一份契约 §4.3 形状的运行结果（只填与归属相关的字段）。"""
    return {"status": "completed", "task_status": "completed",
            "finished_at": "2026-11-20T12:00:00+08:00",
            "data": {"topic": TOPIC,
                     "scope": {"question": QUESTION, "time_window": "2026年",
                               "region": REGION, "basis": BASIS},
                     "sub_questions": list(sub_questions), "key_findings": list(findings),
                     "leads": [], "evidence": list(evidence), "sources": [], "timeline": [],
                     "conflicts": [], "analysis": {}},
            "gaps": [], "errors": [],
            "audit": {"operations": [], "searches": 0, "pages": 0, "llm_calls": 0},
            "report": ""}


def finding_row(*evidence_ids: str, **fields: Any) -> Dict[str, Any]:
    row = {"finding_id": "F1", "statement": "资料显示监测结果符合标准要求",
           "evidence_ids": list(evidence_ids), "support_level": "authoritative"}
    row.update(fields)
    return row


class TestResearchCardAttribution(unittest.TestCase):
    """卡片视图：证据与关键发现的子问题归属（tools_research._research_card）。"""

    def test_evidence_view_uses_singular_sq_id_when_plural_is_absent(self):
        """证据没有 sq_ids 时取流水线写的单数 sq_id。"""
        view = tools_research._evidence_view(evidence_row("E1", sq_id="SQ2"))
        self.assertEqual(view["sq_ids"], ["SQ2"])

    def test_evidence_view_prefers_explicit_sq_ids(self):
        """证据带显式 sq_ids 时显式值优先。"""
        view = tools_research._evidence_view(evidence_row("E1", sq_ids=["SQ1", "SQ3"], sq_id="SQ2"))
        self.assertEqual(view["sq_ids"], ["SQ1", "SQ3"])

    def test_evidence_view_without_attribution_is_empty(self):
        """两种字段都没有（或单数字段为空）→ 空列表，不是 [""]。"""
        self.assertEqual(tools_research._evidence_view(evidence_row("E1"))["sq_ids"], [])
        self.assertEqual(tools_research._evidence_view(evidence_row("E1", sq_id=""))["sq_ids"], [])
        self.assertEqual(tools_research._evidence_view(evidence_row("E1", sq_id=None))["sq_ids"], [])

    def test_finding_sq_ids_are_derived_from_cited_evidence(self):
        """关键发现没写 sq_ids 时，由它引用的证据派生（按引用顺序去重）。"""
        result = card_result(
            evidence=[evidence_row("E1", sq_id="SQ1"),
                      evidence_row("E2", sq_ids=["SQ2", "SQ3"]),
                      evidence_row("E3", sq_id="")],
            findings=[finding_row("E2", "E1", "E3", "E9")])
        card = tools_research._research_card(result)
        self.assertEqual(card["key_findings"][0]["sq_ids"], ["SQ2", "SQ3", "SQ1"])

    def test_finding_sq_ids_explicit_value_wins(self):
        """关键发现带显式 sq_ids 时显式值优先于派生。"""
        result = card_result(evidence=[evidence_row("E1", sq_id="SQ1")],
                             findings=[finding_row("E1", sq_ids=["SQ7"])])
        card = tools_research._research_card(result)
        self.assertEqual(card["key_findings"][0]["sq_ids"], ["SQ7"])

    def test_card_of_old_shape_result_has_empty_attribution(self):
        """向后兼容：证据与发现都不带任何归属字段（旧形状）→ sq_ids 全是空列表，不抛。"""
        result = card_result(sub_questions=[{"sq_id": "SQ1", "text": "旧数据"}],
                             evidence=[evidence_row("E1")],
                             findings=[finding_row("E1")])
        card = tools_research._research_card(result)
        self.assertEqual([e["sq_ids"] for e in card["evidence"]], [[]])
        self.assertEqual([f["sq_ids"] for f in card["key_findings"]], [[]])
        self.assertEqual(card["sub_questions"], [{"sq_id": "SQ1", "text": "旧数据", "status": "",
                                                  "evidence_count": 0}])

    def test_card_keeps_sub_question_coverage_fields(self):
        """子问题的 status / evidence_count 原样进卡片。"""
        result = card_result(sub_questions=[
            {"sq_id": "SQ1", "text": "甲", "status": "covered", "evidence_count": 2},
            {"sq_id": "SQ2", "text": "乙", "status": "no_evidence", "evidence_count": 0}])
        card = tools_research._research_card(result)
        self.assertEqual(card["sub_questions"], [
            {"sq_id": "SQ1", "text": "甲", "status": "covered", "evidence_count": 2},
            {"sq_id": "SQ2", "text": "乙", "status": "no_evidence", "evidence_count": 0}])

    def test_card_of_real_pipeline_run_carries_attribution(self):
        """真实运行结果进卡片：证据归属非空、与子问题的证据数对得上，发现的归属由所引证据派生。"""
        run = run_pipeline(SCENARIO_TEXTS, [NEUTRAL_QUERY], planner_on=True)
        card = tools_research._research_card(run.out)
        self.assertEqual(card["card_type"], "research")
        self.assertEqual([q["status"] for q in card["sub_questions"]], ["covered"] * 3)
        attributed = [e for e in card["evidence"] if e["sq_ids"]]
        self.assertEqual(len(attributed), 3)
        self.assertEqual([e["sq_ids"] for e in card["evidence"]][:4],
                         [["SQ1"], ["SQ2"], ["SQ3"], []])
        for question in card["sub_questions"]:
            owned = [e for e in card["evidence"] if question["sq_id"] in e["sq_ids"]]
            self.assertEqual(len(owned), question["evidence_count"])
        evidence_sq = {e["evidence_id"]: e["sq_ids"] for e in card["evidence"]}
        for finding in card["key_findings"]:
            expected: List[str] = []
            for evidence_id in finding["evidence_ids"]:
                for sq_id in evidence_sq.get(evidence_id, []):
                    if sq_id not in expected:
                        expected.append(sq_id)
            self.assertEqual(finding["sq_ids"], expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
