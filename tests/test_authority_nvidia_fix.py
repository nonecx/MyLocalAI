# -*- coding: utf-8 -*-
"""BUG-24 权威源目录回归（NVIDIA 三域）：目录项字段 / tier 校准 / anchor 候选链路 / 降级。

全离线：检索、取页、模型全部 stub（按阶段脚本化响应），零网络零真实页面读取。
覆盖修复计划阶段 3（BUG-24）与实施契约第 10 节：

  1. `assistant/skills/sources.json` 三个 NVIDIA 目录项字段严格沿用既有条目格式
     （source_id/name/domain/tier/domains/regions/material_types/anchor），
     领域 technology+international、材料类型 公告/财报、anchor=true；
  2. `config/sources_registry.json` 三域落在「官方权威」tier（tier 与目录档位一致，
     不再落「未知来源」），子域按域名边界继承、伪装域名不继承；
  3. 官方公告 URL 走**既有离线 pipeline**：catalog_anchor + official 类别 → 进候选
     并作决定性证据；`nvidianews`/`www`/`investor` 子域按最长目录项归属；
  4. 目录外/伪装来源不会被自动升格（保持既有降级语义：unverified、只作线索、
     不读页、不产证据，不虚构证据）；
  5. 源失效/无法验证（取页失败、检索不可用、目录文件缺失/损坏）正常降级，
     不抛未捕获异常，也不因目录缺失把目录外候选升格。

运行（项目根目录下）：
    .venv\\Scripts\\python.exe -X utf8 -m unittest discover -s tests -p "test_authority_nvidia_fix.py" -v
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.assistant.skills import collect_core as C  # noqa: E402
from mylocalai.assistant.skills.authority import AuthoritySkills  # noqa: E402
from mylocalai.assistant.skills.authority import pipeline as A  # noqa: E402
from mylocalai.retrieval import sources as SRC  # noqa: E402

SOURCES_JSON = ROOT / "src" / "mylocalai" / "assistant" / "skills" / "sources.json"
REGISTRY_JSON = ROOT / "src" / "mylocalai" / "config" / "sources_registry.json"

#: 三个 NVIDIA 官方域 → (公告 URL 路径, 期望目录 source_id)
NVIDIA_DOMAINS = {
    "nvidia.com": ("/news/nvidia-board-reinstates-jensen-huang", "SRC-NVIDIA"),
    "nvidianews.nvidia.com": ("/news/nvidia-board-reinstates-jensen-huang",
                              "SRC-NVIDIA-NEWSROOM"),
    "nvidia.cn": ("/news/nvidia-board-reinstates-jensen-huang", "SRC-NVIDIA-CN"),
}
CATALOG_KEYS = {"source_id", "name", "domain", "tier", "domains", "regions",
                "material_types", "anchor"}

TEXT = "网传 NVIDIA 于 2026-11-23 已解除黄仁勋的总裁与 CEO 职务。"
CLAIM_TEXT = "NVIDIA 于 2026-11-23 已解除黄仁勋的总裁与 CEO 职务。"
ANNOUNCEMENT = ("NVIDIA 董事会今日宣布，即日起恢复黄仁勋先生的总裁、首席执行官与董事职务，"
                "董事会调查仍将继续。")
QUOTE = "即日起恢复黄仁勋先生的总裁、首席执行官与董事职务"
CLOCK = "2026-12-06T00:00:00+00:00"


def _host_of(url):
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _claim(text=CLAIM_TEXT, status="checkable", queries=None, qualifiers=None):
    return {"text": text, "claim_status": status,
            "qualifiers": qualifiers if qualifiers is not None else {},
            "queries": queries if queries is not None else []}


class _Env:
    """一次运行的假环境：检索/取页/模型全部 stub，按阶段脚本化响应（与既有权威测试同款）。"""

    def __init__(self, *, candidates=None, pages=None, fail_urls=None,
                 search_degraded=False, search_error="", claims=None,
                 quotes=None, body_quotes=None, analysis=None):
        self.candidates = candidates or []
        self.pages = pages or {}
        self.fail_urls = set(fail_urls or [])
        self.search_degraded = search_degraded
        self.search_error = search_error
        self.claims = claims if claims is not None else {"claims": [_claim()]}
        self.quotes = quotes or {}
        self.body_quotes = body_quotes or {}
        self.analysis = analysis if analysis is not None else {"analysis": []}
        self.searches = []
        self.fetches = []
        self.llm_calls = []

    def search(self, query, k=6):
        self.searches.append(query)
        if self.search_degraded:
            return {"results": [], "degraded": True,
                    "error": self.search_error or "consent_denied: 外部检索未授权"}
        host = self._site_host(query)
        if host:
            rows = [{"url": url, "title": page.get("title", ""), "snippet": ""}
                    for url, page in self.pages.items() if _host_of(url) == host]
            return {"results": rows[:k], "degraded": False, "error": ""}
        return {"results": list(self.candidates)[:k], "degraded": False, "error": ""}

    def fetch(self, url, *, allowed_domains=None, cancel_check=None, deadline=None):
        self.fetches.append(url)
        page = self.pages.get(url)
        if page is None or url in self.fail_urls:
            return {"status": "error", "category": "network", "detail": "404 Not Found",
                    "url": url, "final_url": ""}
        return {"status": "ok", "url": url, "final_url": url, "domain": _host_of(url),
                "title": page.get("title", ""), "text": page.get("text", ""),
                "bytes": len(page.get("text", "")), "content_type": "text/html",
                "hops": [], "fetched_at": CLOCK, "published_at": None}

    def llm(self, system, user):
        self.llm_calls.append(user)
        if "用户原文：" in user:
            return self.claims, ""
        if "已读正文" in user:
            for body, row in self.body_quotes.items():
                if body in user:
                    return dict(row), ""
            return {"quote": "", "relation": "unclear", "limitations": []}, ""
        if "证据清单" in user:
            return self.analysis, ""
        return None, "llm_no_object"

    @staticmethod
    def _site_host(query):
        import re
        found = re.search(r"(?i)(?<![A-Za-z0-9_.-])site\s*:\s*(\S+)", query)
        return found.group(1).lower().rstrip(".") if found else None


class _NvidiaEnv(_Env):
    """NVIDIA 官方公告场景：候选/页面/引文都指向同一个官方公告地址。"""

    def __init__(self, host="nvidianews.nvidia.com", **kw):
        path, _source_id = NVIDIA_DOMAINS[host]
        url = f"https://{host}{path}"
        title = f"{host} 官方公告：恢复黄仁勋职务"
        pages = {url: {"title": title, "text": ANNOUNCEMENT}}
        pages.update(kw.pop("extra_pages", {}) or {})
        super().__init__(
            candidates=kw.pop("candidates", None) or
            [{"url": url, "title": title, "snippet": ""}],
            pages=pages,
            quotes=kw.pop("quotes", None) or
            {host: {"quote": QUOTE, "relation": "refutes", "limitations": []}},
            body_quotes=kw.pop("body_quotes", None) or
            {ANNOUNCEMENT: {"quote": QUOTE, "relation": "refutes", "limitations": []}},
            **kw)
        self.url = url
        self.title = title
        self.host = host


def _run(env, text=TEXT, **kw):
    skills = AuthoritySkills(search_fn=env.search, fetch_fn=env.fetch, llm_fn=env.llm,
                             clock=lambda: CLOCK, **kw)
    return skills.run(text)


class TestCatalogEntries(unittest.TestCase):
    """sources.json：三个目录项的字段格式、领域、材料类型与 anchor 判定。"""

    def setUp(self):
        raw = json.loads(SOURCES_JSON.read_text(encoding="utf-8"))
        self.rows = [row for row in raw["sources"] if isinstance(row, dict)]
        self.by_domain = {str(row.get("domain")): row for row in self.rows}

    def test_all_entries_share_the_same_field_set(self):
        """字段格式严格沿用既有条目：新增条目不得引入额外/缺失键。"""
        for row in self.rows:
            self.assertEqual(set(row), CATALOG_KEYS, row.get("source_id"))
        for domain in NVIDIA_DOMAINS:
            self.assertIn(domain, self.by_domain)

    def test_nvidia_entries_declare_domain_material_and_anchor(self):
        for domain, (_path, source_id) in NVIDIA_DOMAINS.items():
            row = self.by_domain[domain]
            with self.subTest(domain=domain):
                self.assertEqual(row["source_id"], source_id)
                self.assertTrue(str(row["name"]).strip())
                self.assertEqual(row["domain"], domain)
                self.assertEqual(row["tier"], "官方权威")
                self.assertEqual(row["domains"], ["technology", "international"])
                self.assertEqual(row["material_types"], ["公告", "财报"])
                self.assertTrue(row["anchor"], "官方公告要能进权威核验候选，必须登记为锚点")
                self.assertIsInstance(row["regions"], list)
                self.assertTrue(row["regions"])
                for region in row["regions"]:
                    self.assertIn(region, ("CN", "GLOBAL"), domain)

    def test_source_ids_and_domains_are_unique(self):
        ids = [row["source_id"] for row in self.rows]
        domains = [row["domain"] for row in self.rows]
        self.assertEqual(len(ids), len(set(ids)), "source_id 重复会串用核验结论")
        self.assertEqual(len(domains), len(set(domains)), "domain 重复会让目录匹配歧义")


class TestRegistryTier(unittest.TestCase):
    """config/sources_registry.json：三域档位与目录档位一致（不落「未知来源」）。"""

    def test_registry_declares_three_domains_under_official_tier(self):
        raw = json.loads(REGISTRY_JSON.read_text(encoding="utf-8"))
        official = raw["tiers"]["官方权威"]
        for domain in NVIDIA_DOMAINS:
            self.assertIn(domain, official)
        # 别的档不得重复登记同一域名（否则最长匹配结果取决于遍历顺序）
        for tier, domains in raw["tiers"].items():
            if tier == "官方权威":
                continue
            for domain in NVIDIA_DOMAINS:
                self.assertNotIn(domain, domains)

    def test_classify_domain_returns_official_tier(self):
        for host in NVIDIA_DOMAINS:
            with self.subTest(host=host):
                self.assertEqual(SRC.classify_domain(f"https://{host}/news/x"),
                                 SRC.TIER_OFFICIAL)
                # 子域按域名边界继承官方档（与既有 xinhuanet.com 同口径）
                self.assertEqual(SRC.classify_domain(f"https://www.{host}/news/x"),
                                 SRC.TIER_OFFICIAL)

    def test_lookalike_hosts_do_not_inherit_official_tier(self):
        for url in ("https://nvidia.com.evil.example/news",
                    "https://nvidianews.nvidia.com.evil.example/news",
                    "https://fake-nvidia.com/news",
                    "https://fake-nvidia.cn/news",
                    "https://nvidia.com.cn/news"):
            with self.subTest(url=url):
                self.assertEqual(SRC.classify_domain(url), SRC.TIER_UNKNOWN)
                self.assertNotIn("官方", SRC.source_kind(url))


class TestClassifySourceAnchor(unittest.TestCase):
    """collect_core.classify_source：anchor/类别/核验方式（离线纯判定）。"""

    def test_three_domains_are_catalog_anchors(self):
        cfg = C.load_authority_config()
        for domain, (_path, source_id) in NVIDIA_DOMAINS.items():
            info = C.classify_source(f"https://{domain}/news/announcement")
            with self.subTest(domain=domain):
                self.assertEqual(info.source_id, source_id)
                self.assertEqual(info.domain, domain)
                self.assertEqual(info.tier, "官方权威")
                self.assertEqual(info.authority_class, "official")
                self.assertEqual(info.verification, "catalog_anchor")
                self.assertTrue(info.anchor)
                self.assertIn("信源目录锚点", info.verification_basis)
                # 目录锚点且类别在决定性集合内 → 可作证明/反驳证据
                self.assertTrue(C.is_decisive_source(info, authority_config=cfg))

    def test_subdomains_map_to_longest_catalog_entry(self):
        news = C.classify_source("https://nvidianews.nvidia.com/news/x")
        self.assertEqual(news.domain, "nvidianews.nvidia.com",
                         "nvidianews 子域不能被 nvidia.com 目录项吞并")
        self.assertEqual(news.source_id, "SRC-NVIDIA-NEWSROOM")
        investor = C.classify_source(
            "https://investor.nvidia.com/news/press-release-details/2026/x/default.aspx")
        self.assertEqual(investor.domain, "nvidia.com")
        self.assertEqual(investor.source_id, "SRC-NVIDIA")
        self.assertEqual(investor.verification, "catalog_anchor")
        cn = C.classify_source("https://www.nvidia.cn/news/x")
        self.assertEqual(cn.domain, "nvidia.cn")

    def test_directory_outside_is_not_upgraded(self):
        for host in ("nvidia-rumor.example", "nvidianews.nvidia.com.evil.example",
                     "fake-nvidia.cn"):
            info = C.classify_source(f"https://{host}/news")
            with self.subTest(host=host):
                self.assertEqual(info.authority_class, "unverified")
                self.assertEqual(info.verification, "unverified")
                self.assertFalse(info.anchor)

    def test_catalog_anchor_domains_helper_contains_three(self):
        domains = A._catalog_anchor_domains()
        for domain in NVIDIA_DOMAINS:
            self.assertIn(domain, domains)


class TestPipelineCandidate(unittest.TestCase):
    """既有离线 pipeline：官方公告进候选 → 读页 → 引文 → 决定性证据。"""

    def test_official_announcement_enters_candidates_and_is_decisive(self):
        for host in NVIDIA_DOMAINS:
            env = _NvidiaEnv(host)
            result = _run(env)
            with self.subTest(host=host):
                sources = [s for s in result["data"]["sources"] if s["domain"] == host]
                self.assertEqual(len(sources), 1, result["data"]["sources"])
                source = sources[0]
                self.assertEqual(source["verification"], "catalog_anchor")
                self.assertEqual(source["authority_class"], "official")
                self.assertEqual(source["tier"], "官方权威")
                self.assertTrue(source["verified"])
                # 真的读了官方公告页，并按代码拼出的 site: 定向检索过该域
                self.assertEqual(env.fetches, [env.url])
                self.assertTrue(any(q.startswith(f"site:{host}") for q in env.searches))
                self.assertEqual(result["audit"]["pages"], 1)
                evidence = result["data"]["evidence"]
                self.assertEqual(len(evidence), 1)
                self.assertEqual(evidence[0]["domain"], host)
                self.assertEqual(evidence[0]["verification"], "catalog_anchor")
                self.assertEqual(evidence[0]["quote"], QUOTE)
                claim = result["data"]["claims"][0]
                self.assertEqual(claim["balance"], "refuted")
                self.assertEqual(claim["lean"], "refutes")
                self.assertEqual(claim["refuting_ids"], ["E1"])
                self.assertEqual(
                    claim["conclusion"],
                    "在可核查范围内，权威资料可以直接反驳该说法："
                    f"{env.title}。")
                self.assertEqual(result["status"], "completed")


class TestNoAutoUpgrade(unittest.TestCase):
    """目录外来源保持既有降级语义：不自动升格、不读页、不虚构证据。"""

    def test_unknown_domain_never_auto_promoted(self):
        host = "nvidia-rumor.example"
        url = f"https://{host}/news/nvidia-board-reinstates-jensen-huang"
        page = "本站为 NVIDIA 官方公告页面：" + ANNOUNCEMENT
        env = _Env(candidates=[{"url": url, "title": "自称 NVIDIA 官方公告", "snippet": ""}],
                   pages={url: {"title": "自称 NVIDIA 官方公告", "text": page}})
        result = _run(env)
        source = [s for s in result["data"]["sources"] if s["domain"] == host][0]
        self.assertEqual(source["verification"], "unverified")
        self.assertFalse(source["verified"])
        self.assertIn("目录外", source["verification_basis"])
        self.assertEqual(env.fetches, [], "目录外候选不该被读页取证")
        self.assertEqual(result["data"]["evidence"], [])
        claim = result["data"]["claims"][0]
        self.assertEqual(claim["balance"], "insufficient")
        self.assertEqual(claim["lean"], "none")
        self.assertEqual(claim["conclusion"], "没有找到能证明或反驳该说法的权威资料。")
        self.assertEqual(result["status"], "completed")

    def test_lookalike_of_newsroom_stays_unverified(self):
        host = "nvidianews.nvidia.com.evil.example"
        info = C.classify_source(f"https://{host}/news/x")
        self.assertEqual(info.verification, "unverified")
        self.assertFalse(info.anchor)


class TestDegradation(unittest.TestCase):
    """源失效/无法验证时正常降级：有降级出口，不抛未捕获异常。"""

    def test_official_page_fetch_failure_degrades_to_partial(self):
        env = _NvidiaEnv()
        env.fail_urls.add(env.url)
        result = _run(env)   # 不抛即通过：取页失败按错误记录，不当成"页面无引文"
        self.assertEqual(result["data"]["evidence"], [])
        self.assertEqual(result["status"], "partial")
        self.assertTrue(any(e["category"] == "network" for e in result["errors"]))
        self.assertEqual(result["data"]["claims"][0]["balance"], "insufficient")

    def test_search_unavailable_degrades_without_fetch(self):
        env = _NvidiaEnv(search_degraded=True,
                         search_error="consent_denied: 外部检索未授权")
        result = _run(env)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(env.fetches, [], "检索不可用时不该有任何读页")
        self.assertEqual(result["data"]["evidence"], [])
        self.assertTrue(any(e["category"] == "search_unavailable"
                            for e in result["errors"]))

    def test_catalog_missing_or_corrupt_degrades_without_promotion(self):
        """目录文件缺失/损坏 = 没有目录锚点：候选回落 unverified，不抛、不升格。"""
        host = "nvidianews.nvidia.com"
        with TemporaryDirectory() as tmp:
            missing = Path(tmp) / "sources.json"
            corrupt = Path(tmp) / "corrupt.json"
            corrupt.write_text("{not json", encoding="utf-8")
            for path, label in ((missing, "缺失"), (corrupt, "损坏")):
                env = _NvidiaEnv(host)
                with self.subTest(catalog=label), \
                        mock.patch.object(A, "_SOURCES_PATH", path):
                    self.assertEqual(A._catalog_anchor_domains(), set())
                    result = _run(env)
                    source = [s for s in result["data"]["sources"]
                              if s["domain"] == host][0]
                    self.assertEqual(source["verification"], "unverified")
                    self.assertFalse(source["verified"])
                    self.assertEqual(result["data"]["evidence"], [])
                    self.assertIn(result["status"], ("completed", "partial"))

    def test_collect_core_catalog_missing_keeps_source_unverified(self):
        with TemporaryDirectory() as tmp:
            missing = Path(tmp) / "sources.json"
            with mock.patch.object(C, "_SOURCES_PATH", missing):
                info = C.classify_source("https://nvidianews.nvidia.com/news/x")
        self.assertEqual(info.tier, "官方权威")      # 注册表仍认得档位
        self.assertEqual(info.verification, "unverified")   # 目录缺失 = 没有锚点
        self.assertFalse(info.anchor)


if __name__ == "__main__":
    unittest.main(verbosity=2)
