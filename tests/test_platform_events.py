# -*- coding: utf-8 -*-
"""确定性事件聚类测试（W7）：scan31 金标、资料/聚合页、阶段、时间窗、跨年、指纹与幂等。

运行：``PYTHONPATH=<worktree>/src python -m unittest tests.test_platform_events``
扫描数据来自 data/dossier.db 的 feed_entries 83–89（只读抄录为 fixture，测试不读生产库）。
"""

from __future__ import annotations

import copy
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.platform.events import cluster_events  # noqa: E402

QUERY = "美国中期大选"
E_SCORE_31 = 37.63944574177961


def _scan31_entries():
    """scan_id=31 / query_id=13（「美国中期大选」）的 7 条条目（E83–E89 原文，只读抄录）。"""
    return [
        {
            "id": 83,
            "title": "美国在政治极化与民生困境中迎来中期选举-新华网",
            "url": "http://www.xinhuanet.com/20261102/98f3c4e3336b4d13abed4a8cf7c390bc/c.html",
            "domain": "xinhuanet.com",
            "domain_tier": "权威媒体/辟谣平台",
            "snippet": "截至10月30日,中期选举的政治广告投入及预订金额已突破116亿美元,创美国选举周期广告支出新高...",
            "discovered_at": "2026-11-02",
            "e_score": E_SCORE_31,
            "risk_level": "notice",
            "status": "screened",
            "verdict_label": "",
            "deep_status": "not_triggered",
        },
        {
            "id": 84,
            "title": "美国中期选举将于11月3日举行 _光明网",
            "url": "https://world.gmw.cn/2026-10/23/content_39062094.htm",
            "domain": "world.gmw.cn",
            "domain_tier": "权威媒体/辟谣平台",
            "snippet": "2026年10月23日 -",
            "discovered_at": "2026-10-23",
            "e_score": E_SCORE_31,
            "risk_level": "notice",
            "status": "screened",
            "verdict_label": "",
            "deep_status": "not_triggered",
        },
        {
            "id": 85,
            "title": "北美观察丨美国中期选举倒计时 选情生变官司不断_新闻频道_央视网(cctv.com)",
            "url": "https://news.cctv.com/2026/10/31/ARTIKdhCs46MXDh2NM8ANRmy261031.shtml",
            "domain": "news.cctv.com",
            "domain_tier": "权威媒体/辟谣平台",
            "snippet": "当地时间10月30日,距离美国中期选举投票仅剩四天之际,美国知名选举分析机构库克政治报告当天...",
            "discovered_at": "2026-10-31",
            "e_score": E_SCORE_31,
            "risk_level": "notice",
            "status": "screened",
            "verdict_label": "",
            "deep_status": "not_triggered",
        },
        {
            "id": 86,
            "title": "江宇舟|两个美国,多个驴象:中期选举后的角力与共识",
            "url": "http://baijiahao.baidu.com/s?id=1883240606990336785&wfr=spider&for=pc",
            "domain": "baijiahao.baidu.com",
            "domain_tier": "自媒体/UGC",
            "snippet": "在无法解决基层民生困局的情况下，“两个美国、多个驴象”的矛盾将更为突出，未来两年的美国政坛将陷入一种攻讦、甩锅与勾结并存的态势，并且将矛头指向那个“最大的公约数”。一、“金手指”的陨落——本次中期选举特朗普的最大损失 中期选举后白宫跛脚，是美国政坛的常态。但本次选举对共和党来说依然是全方位的...",
            "discovered_at": "2026-11-30",
            "e_score": E_SCORE_31,
            "risk_level": "notice",
            "status": "screened",
            "verdict_label": "",
            "deep_status": "not_triggered",
        },
        {
            "id": 87,
            "title": "美国中期大选的最新相关消息",
            "url": "https://3g.cnfol.com/news/guojicaijing/20261217/32448593.shtml",
            "domain": "3g.cnfol.com",
            "domain_tier": "未知来源",
            "snippet": "",
            "discovered_at": "2026-12-17",
            "e_score": E_SCORE_31,
            "risk_level": "notice",
            "status": "screened",
            "verdict_label": "",
            "deep_status": "not_triggered",
        },
        {
            "id": 88,
            "title": "美国中期选举",
            "url": "https://www.cls.cn/subject/12983",
            "domain": "cls.cn",
            "domain_tier": "未知来源",
            "snippet": "2026年11月10日 -",
            "discovered_at": "2026-11-10",
            "e_score": E_SCORE_31,
            "risk_level": "notice",
            "status": "screened",
            "verdict_label": "",
            "deep_status": "not_triggered",
        },
        {
            "id": 89,
            "title": "“对特朗普的公投”:中期选举后美国政治版图的历史性重组",
            "url": "http://www.beijingreview.com.cn/shishi/202611/t20261104_800450380.html",
            "domain": "beijingreview.com.cn",
            "domain_tier": "未知来源",
            "snippet": "美国2026年中期选举计票结果显示,民主党赢得胜利,完全控制了美国参、众两院。美国总统特朗普对《纽约时报》表示,“绝对愿意接受选举结果”,但同时强调了手中的“终极权力”否决权。 美国全国广播公司的报道表示,一项全国性出口民调结果显示,超过四成选民将此次中期选举视为向特朗普表达不满、给予其政治惩罚的机会。事实...",
            "discovered_at": "2026-11-04",
            "e_score": E_SCORE_31,
            "risk_level": "notice",
            "status": "verified",
            "verdict_label": "无可核实陈述",
            "deep_status": "degraded",
        },
    ]


def _entry(eid, title, *, snippet="这是一段用于测试的正文摘要，包含具体信息。", day="2026-11-02", **overrides):
    """构造一条非页面的测试条目（默认 stage=other、非页面）。"""
    entry = {
        "id": eid,
        "title": title,
        "url": f"https://example.com/article/{eid}",
        "domain": "example.com",
        "domain_tier": "一般门户媒体",
        "snippet": snippet,
        "discovered_at": day,
        "e_score": 10.0,
        "risk_level": "notice",
        "status": "screened",
        "verdict_label": "",
        "deep_status": "not_triggered",
    }
    entry.update(overrides)
    return entry


def _member_ids(result):
    return [[m for m in e["entry_ids"]] for e in result["events"]]


def _all_event_ids(result):
    return sorted(i for e in result["events"] for i in e["entry_ids"])


class TestScan31Gold(unittest.TestCase):
    """scan31 金标：A={E83,E84,E85}（选前），B={E89,E86}（选后）；E87/E88 为资料/聚合页。"""

    def setUp(self):
        self.entries = _scan31_entries()
        self.result = cluster_events(self.entries, QUERY)

    def test_two_events_a_and_b(self):
        events = self.result["events"]
        self.assertEqual([e["event_id"] for e in events], ["EV1", "EV2"])
        a, b = events
        self.assertEqual(set(a["entry_ids"]), {83, 84, 85})
        self.assertEqual(set(b["entry_ids"]), {89, 86})
        self.assertEqual(a["event_stage"], "pre")
        self.assertEqual(b["event_stage"], "post")
        self.assertEqual(a["method"], "rule_v1")
        self.assertEqual(b["method"], "rule_v1")
        # 每个非页面条目只属于一个事件；7 条 → 5 条进事件（3+2）+ 2 条页面。
        self.assertEqual(sorted(a["entry_ids"] + b["entry_ids"]), [83, 84, 85, 86, 89])
        self.assertEqual(a["entry_count"], 3)
        self.assertEqual(b["entry_count"], 2)

    def test_entry_ids_ordered_by_discovered_at(self):
        a, b = self.result["events"]
        # A：E84(10-23) → E85(10-31) → E83(11-02)
        self.assertEqual(a["entry_ids"], [84, 85, 83])
        self.assertEqual(a["time_range"], {"start": "2026-10-23", "end": "2026-11-02"})
        # B：E89(11-04) → E86(11-30)
        self.assertEqual(b["entry_ids"], [89, 86])
        self.assertEqual(b["time_range"], {"start": "2026-11-04", "end": "2026-11-30"})

    def test_representatives(self):
        a, b = self.result["events"]
        # A 无 verified：三条同为权威媒体(tier_rank=1)，取摘要最长者 E83(51 字 > E85 49 字 > E84 13 字)。
        self.assertEqual(a["representative_entry_id"], 83)
        self.assertEqual(a["title"], "美国在政治极化与民生困境中迎来中期选举-新华网")
        self.assertTrue(a["snippet"].startswith("截至10月30日"))
        # B：E89 status=verified 优先于 tier；尽管其档位为未知来源、摘要最长。
        self.assertEqual(b["representative_entry_id"], 89)
        self.assertEqual(b["title"], "“对特朗普的公投”:中期选举后美国政治版图的历史性重组")
        self.assertTrue(b["snippet"].startswith("美国2026年中期选举计票结果显示"))

    def test_pages_aggregator_and_topic_hub(self):
        self.assertEqual(
            self.result["pages"],
            [
                {"entry_id": 87, "page_kind": "aggregator"},  # 泛标题"最新相关消息"
                {"entry_id": 88, "page_kind": "topic_hub"},  # URL 含 /subject/（且短标题+仅日期摘要）
            ],
        )
        member_ids = set(_all_event_ids(self.result))
        self.assertEqual(member_ids & {87, 88}, set())

    def test_sources_tiers_and_counts(self):
        a, b = self.result["events"]
        self.assertEqual(a["source_count"], 3)
        self.assertEqual(
            [s["domain"] for s in a["sources"]],
            ["news.cctv.com", "world.gmw.cn", "xinhuanet.com"],
        )
        self.assertEqual([s["entry_id"] for s in a["sources"]], [85, 84, 83])
        for src in a["sources"]:
            self.assertEqual(src["tier"], "权威媒体/辟谣平台")
            self.assertEqual(src["tier_rank"], 1)
        self.assertEqual(b["source_count"], 2)
        self.assertEqual(
            [(s["domain"], s["tier"], s["tier_rank"], s["entry_id"]) for s in b["sources"]],
            [
                ("baijiahao.baidu.com", "自媒体/UGC", 3, 86),
                ("beijingreview.com.cn", "未知来源", 4, 89),
            ],
        )

    def test_risk_e_score_and_reasons(self):
        a, b = self.result["events"]
        for event in (a, b):
            self.assertEqual(event["risk_level"], "notice")
            self.assertAlmostEqual(event["e_score"], E_SCORE_31, places=10)
            self.assertIsInstance(event["reasons"], list)
            self.assertTrue(event["reasons"])
            self.assertIn("title_2gram_overlap>=2", event["reasons"])
        self.assertIn("stage=pre", a["reasons"])
        self.assertIn("stage=post", b["reasons"])
        self.assertIn("window_days<=30", a["reasons"])

    def test_repeat_and_reorder_are_identical(self):
        snapshot = copy.deepcopy(self.entries)
        self.assertEqual(cluster_events(self.entries, QUERY), self.result)
        self.assertEqual(self.entries, snapshot)  # 不修改输入
        reordered = copy.deepcopy(self.entries)
        random.Random(31).shuffle(reordered)
        self.assertEqual(cluster_events(reordered, QUERY), self.result)

    def test_cluster_events_ignores_query_alias_by_url_and_markers(self):
        # 即使 query 为空/None，/subject/ 与泛标题规则仍生效（页面不依赖 query 文本）。
        result = cluster_events(self.entries, None)
        self.assertEqual(
            result["pages"],
            [
                {"entry_id": 87, "page_kind": "aggregator"},
                {"entry_id": 88, "page_kind": "topic_hub"},
            ],
        )
        self.assertEqual([set(e["entry_ids"]) for e in result["events"]], [{83, 84, 85}, {86, 89}])


class TestEmptyAndMalformed(unittest.TestCase):
    def test_empty_input(self):
        self.assertEqual(cluster_events([], QUERY), {"events": [], "pages": []})
        self.assertEqual(cluster_events(None, QUERY), {"events": [], "pages": []})
        self.assertEqual(cluster_events(None, None), {"events": [], "pages": []})

    def test_all_pages_yield_no_events(self):
        entries = [
            _entry(1, "美国中期大选", url="https://example.com/topic/1"),  # 标题==query → aggregator
            _entry(2, "美国中期大选最新消息", url="https://example.com/topic/2"),  # 泛标题 → aggregator
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(result["events"], [])
        self.assertEqual(
            result["pages"],
            [
                {"entry_id": 1, "page_kind": "aggregator"},
                {"entry_id": 2, "page_kind": "aggregator"},
            ],
        )

    def test_malformed_entries_are_ignored(self):
        entries = [
            None,
            "not-a-dict",
            {"title": "缺少 id 的条目"},
            {"id": None, "title": "id 为 None"},
            _entry(1, "某地发布重要情况通报说明"),
            _entry(1, "重复 id 只取首次出现的条目"),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_all_event_ids(result), [1])
        self.assertEqual(result["events"][0]["title"], "某地发布重要情况通报说明")


class TestPageRules(unittest.TestCase):
    def test_page_kinds_and_non_pages(self):
        entries = [
            # /subject/ → topic_hub（即使标题长、摘要完整）
            _entry(101, "深度专题：美国中期选举全景报道",
                   url="https://news.example.com/subject/12345",
                   snippet="这里是专题页的完整介绍文字，不是一篇文章。"),
            # 标题归一化后等于 query → aggregator
            _entry(102, "美国中期大选", snippet="聚合话题页，包含很多条更新与背景资料。"),
            # 泛标题标记 → aggregator
            _entry(103, "美国中期大选最新消息滚动播报", snippet="持续更新的消息列表页面内容。"),
            _entry(104, "关于美国中期大选的相关消息汇总", snippet="聚合多条新闻链接的页面内容。"),
            # 空摘要 + 极短标题（≤8 字）→ topic_hub
            _entry(105, "美国中期选举", snippet=""),
            # 仅日期摘要 + 极短标题 → topic_hub
            _entry(106, "美国中期选举", snippet="2026年11月10日 -"),
            # 仅日期摘要但标题不短 → 不是页面（与 E84 同类）
            _entry(107, "美国中期选举将于11月3日举行", snippet="2026年10月23日 -"),
            # 短标题但摘要有实质内容 → 不是页面
            _entry(108, "选举速报", snippet="这是一段有实质内容的正文摘要。"),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(
            result["pages"],
            [
                {"entry_id": 101, "page_kind": "topic_hub"},
                {"entry_id": 102, "page_kind": "aggregator"},
                {"entry_id": 103, "page_kind": "aggregator"},
                {"entry_id": 104, "page_kind": "aggregator"},
                {"entry_id": 105, "page_kind": "topic_hub"},
                {"entry_id": 106, "page_kind": "topic_hub"},
            ],
        )
        self.assertEqual(_all_event_ids(result), [107, 108])

    def test_title_with_query_alias_is_not_equal(self):
        # 契约是"归一化后等于 query"：近义别名/带站名尾巴的标题不算聚合页（E88 由 /subject/ 与短标题规则命中）。
        entries = [
            _entry(201, "美国中期大选将于11月3日举行-某网站"),
            _entry(202, "美国中期选举", url="https://example.com/topic/202",
                   snippet="这是一篇有完整正文摘要的文章，不是聚合页。"),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(result["pages"], [])
        self.assertEqual(_all_event_ids(result), [201, 202])

    def test_date_only_detection_variants(self):
        entries = [
            _entry(301, "美国中期选举", snippet="2026-11-10"),
            _entry(302, "美国中期选举", snippet="2026/11/10 08:30"),
            _entry(303, "美国中期选举", snippet="11月10日 -"),
            _entry(304, "美国中期选举", snippet="2026年11月10日 08:30 -"),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual([p["entry_id"] for p in result["pages"]], [301, 302, 303, 304])
        self.assertTrue(all(p["page_kind"] == "topic_hub" for p in result["pages"]))

    def test_url_with_subject_in_query_not_path_is_not_hub(self):
        entries = [_entry(401, "美国中期选举深度分析报道",
                          url="https://example.com/search?q=/subject/12983",
                          snippet="这里有完整的正文摘要内容。")]
        result = cluster_events(entries, QUERY)
        self.assertEqual(result["pages"], [])
        self.assertEqual(len(result["events"]), 1)


class TestStageRules(unittest.TestCase):
    def test_pre_post_other_stay_separate(self):
        # 三条标题共享"美国/中期/选举"4 个 2-gram、同日、同年：只靠阶段不同就不应合并。
        entries = [
            _entry(1, "美国中期选举将于11月3日举行", day="2026-11-01"),  # pre（将于/举行）
            _entry(2, "美国中期选举结果出炉", day="2026-11-04"),  # post（结果）
            _entry(3, "美国中期选举观察", day="2026-11-02"),  # other
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1], [2], [3]])
        self.assertEqual([e["event_stage"] for e in result["events"]], ["pre", "post", "other"])

    def test_stage_keywords(self):
        cases = [
            ("美国中期选举将于11月3日举行", "pre"),
            ("美国中期选举投票日临近", "pre"),
            ("美国中期选举进入倒计时", "pre"),
            ("美国中期选举投票前最后冲刺", "pre"),
            ("美国在极化中迎来中期选举", "pre"),
            ("美国中期选举结果出炉", "post"),
            ("美国中期选举计票工作展开", "post"),
            ("民主党赢得中期选举", "post"),
            ("美国中期选举选后分析", "post"),
            ("中期选举之后的政治格局", "post"),
            ("中期选举后的美国政坛", "post"),
            ("对特朗普的公投", "post"),
            ("中期选举后的角力与共识", "post"),
            ("中期选举后美国政治版图的历史性重组", "post"),
            ("美国中期选举观察评论", "post"),
            ("美国中期选举观察", "other"),
        ]
        for title, expected in cases:
            with self.subTest(title=title):
                entries = [_entry(1, title), _entry(2, "完全无关的另一条内容播报")]
                result = cluster_events(entries, QUERY)
                stages = {e["representative_entry_id"]: e["event_stage"] for e in result["events"]}
                self.assertEqual(stages.get(1), expected)

    def test_pre_takes_priority_when_both_markers_present(self):
        # 契约顺序 pre → post：同时含 pre 与 post 锚点词时归 pre。
        entries = [_entry(1, "美国中期选举将于11月3日举行，结果即将揭晓")]
        result = cluster_events(entries, QUERY)
        self.assertEqual(result["events"][0]["event_stage"], "pre")


class TestSimilarityAndWindow(unittest.TestCase):
    def test_bigram_overlap_requires_at_least_two(self):
        # 仅共享 1 个 2-gram（"丙丁"）、4-gram 指纹为 0 → 不合并。
        result = cluster_events(
            [_entry(1, "甲乙丙丁"), _entry(2, "丙丁戊己")], QUERY
        )
        self.assertEqual(_member_ids(result), [[1], [2]])
        # 共享 2 个 2-gram（"乙丙"、"丙丁"），指纹仍为 0 → 靠大二元组交集合并。
        result = cluster_events(
            [_entry(3, "甲乙丙丁"), _entry(4, "乙丙丁戊")], QUERY
        )
        self.assertEqual(_member_ids(result), [[3, 4]])
        self.assertIn("title_2gram_overlap>=2", result["events"][0]["reasons"])

    def test_title_similarity_threshold_merges_two_char_title(self):
        # 2 字标题只有 1 个 2-gram（不满足 ≥2），但指纹完全一致（1.0）→ 走 similarity 分支。
        entries = [
            _entry(1, "选举", snippet="详细报道正文内容第一段。"),
            _entry(2, "选举", snippet="详细报道正文内容第二段。"),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1, 2]])
        reasons = result["events"][0]["reasons"]
        self.assertIn("title_similarity>=0.72", reasons)
        self.assertNotIn("title_2gram_overlap>=2", reasons)
        # 阈值可调：1.0 仍命中；1.01 不命中（且 2-gram 交集仅 1）→ 拆成两个事件。
        self.assertEqual(_member_ids(cluster_events(entries, QUERY, threshold=1.0)), [[1, 2]])
        self.assertEqual(
            _member_ids(cluster_events(entries, QUERY, threshold=1.01)), [[1], [2]]
        )

    def test_dated_pairs_need_same_stage_even_with_identical_title(self):
        entries = [
            _entry(1, "美国中期选举投票日观察", day="2026-11-01"),  # pre
            _entry(2, "美国中期选举投票日观察", day="2026-11-30"),  # 同标题同阶段：会合并
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1, 2]])

        entries = [
            _entry(1, "美国中期选举投票日", day="2026-11-01"),  # pre
            _entry(2, "美国中期选举结果出炉", day="2026-11-02"),  # post，4 个 2-gram 重合
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1], [2]])

    def test_window_days_boundary_and_custom(self):
        within = [
            _entry(1, "甲乙丙丁", day="2026-01-01"),
            _entry(2, "乙丙丁戊", day="2026-01-31"),  # 差 30 天（含边界）
        ]
        self.assertEqual(_member_ids(cluster_events(within, QUERY)), [[1, 2]])

        beyond = [
            _entry(1, "甲乙丙丁", day="2026-01-01"),
            _entry(2, "乙丙丁戊", day="2026-02-01"),  # 差 31 天 > 30
        ]
        self.assertEqual(_member_ids(cluster_events(beyond, QUERY)), [[1], [2]])
        self.assertEqual(
            _member_ids(cluster_events(beyond, QUERY, window_days=31)), [[1, 2]]
        )
        self.assertEqual(
            _member_ids(cluster_events(beyond, QUERY, window_days=10)), [[1], [2]]
        )

    def test_same_day_and_zero_window_merge(self):
        entries = [
            _entry(1, "甲乙丙丁", day="2026-01-01"),
            _entry(2, "乙丙丁戊", day="2026-01-01"),
        ]
        self.assertEqual(_member_ids(cluster_events(entries, QUERY, window_days=0)), [[1, 2]])

    def test_transitive_single_linkage_within_stage_and_year(self):
        # A≈B（共享甲乙、乙丙）、B≈C（共享丙戊、甲乙）、A 与 C 仅共享甲乙（<2）：单链接应并成一簇。
        entries = [
            _entry(1, "甲乙丙丁", day="2026-03-01"),
            _entry(2, "甲乙丙戊", day="2026-03-05"),
            _entry(3, "丙戊甲乙", day="2026-03-10"),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1, 2, 3]])
        self.assertEqual(result["events"][0]["entry_count"], 3)


class TestCrossYear(unittest.TestCase):
    def test_no_merge_across_year_even_within_window(self):
        entries = [
            _entry(1, "美国中期选举结果出炉", day="2026-12-28"),
            _entry(2, "美国中期选举结果出炉", day="2027-01-03"),  # 仅差 6 天、标题完全相同
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1], [2]])
        self.assertEqual([e["event_stage"] for e in result["events"]], ["post", "post"])
        self.assertEqual(result["events"][0]["time_range"], {"start": "2026-12-28", "end": "2026-12-28"})
        self.assertEqual(result["events"][1]["time_range"], {"start": "2027-01-03", "end": "2027-01-03"})

    def test_same_month_different_year_not_merged(self):
        entries = [
            _entry(1, "甲乙丙丁", day="2025-11-02"),
            _entry(2, "乙丙丁戊", day="2026-11-02"),
        ]
        self.assertEqual(_member_ids(cluster_events(entries, QUERY)), [[1], [2]])

    def test_missing_date_never_bridges_two_years(self):
        # 2026 与 2027 两个同标题簇本身不合并；缺失日期条目仅按指纹挂靠一个簇，不得桥接成跨年簇。
        entries = [
            _entry(1, "同一篇报道标题内容", day="2026-12-30"),
            _entry(2, "同一篇报道标题内容", day="2027-01-02"),
            _entry(3, "同一篇报道标题内容", day=None),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1, 3], [2]])
        for event in result["events"]:
            years = set()
            for eid in event["entry_ids"]:
                day = next(x["discovered_at"] for x in entries if x["id"] == eid)
                if day:
                    years.add(day[:4])
            self.assertLessEqual(len(years), 1, event)
        # 缺失日期条目的 time_range 不污染已有日期范围。
        self.assertEqual(result["events"][0]["time_range"], {"start": "2026-12-30", "end": "2026-12-30"})


class TestMissingDate(unittest.TestCase):
    def test_missing_date_pairs_only_cluster_by_fingerprint(self):
        # 2-gram 交集达标（乙丙、丙丁）但指纹为 0 → 缺失日期不按 2-gram 聚。
        entries = [
            _entry(1, "甲乙丙丁", day=None),
            _entry(2, "乙丙丁戊", day=""),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1], [2]])
        for event in result["events"]:
            self.assertIn("missing_date:fingerprint_only", event["reasons"])
            self.assertEqual(event["time_range"], {"start": "", "end": ""})

    def test_missing_date_identical_titles_merge_by_fingerprint(self):
        entries = [
            _entry(1, "某地发布重要情况通报说明", day=None),
            _entry(2, "某地发布重要情况通报说明", day="日期不详"),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1, 2]])
        event = result["events"][0]
        self.assertIn("missing_date:fingerprint_only", event["reasons"])
        self.assertIn("title_similarity>=0.72", event["reasons"])
        self.assertEqual(event["time_range"], {"start": "", "end": ""})
        self.assertEqual(event["representative_entry_id"], 1)

    def test_missing_date_attaches_to_dated_cluster_by_fingerprint(self):
        entries = [
            _entry(1, "某地发布重要情况通报说明", day="2026-11-02"),
            _entry(2, "某地发布重要情况通报说明", day=None),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1, 2]])
        event = result["events"][0]
        self.assertIn("missing_date:fingerprint_only", event["reasons"])
        self.assertEqual(event["time_range"], {"start": "2026-11-02", "end": "2026-11-02"})
        self.assertEqual(event["representative_entry_id"], 1)

    def test_missing_date_does_not_attach_by_bigram_only(self):
        # 缺失日期条目与有日期条目 2-gram 重合 2 个，但指纹为 0 → 不挂靠（只按指纹）。
        entries = [
            _entry(1, "甲乙丙丁", day="2026-11-02"),
            _entry(2, "乙丙丁戊", day=None),
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1], [2]])


class TestEventCardFields(unittest.TestCase):
    def test_representative_prefers_verified_then_tier_then_snippet_length(self):
        base = dict(day="2026-11-01")
        a = _entry(201, "美国中期选举投票日观察", snippet="自媒体长摘要内容非常长非常长非常长非常长非常长", domain_tier="自媒体/UGC", **base)
        b = _entry(202, "美国中期选举投票日观察", snippet="权威短摘要", domain_tier="权威媒体/辟谣平台", **base)
        c = _entry(203, "美国中期选举投票日观察", snippet="短", domain_tier="未知来源", status="verified", **base)
        # 1) verified 优先：E203 虽 tier 最差、摘要最短，仍当代表。
        event = cluster_events([a, b, c], QUERY)["events"][0]
        self.assertEqual(event["entry_count"], 3)
        self.assertEqual(event["representative_entry_id"], 203)
        # 2) 无 verified：tier_rank 小者优先（B 权威媒体 rank1 < A 自媒体 rank3），不看摘要长度。
        event = cluster_events([a, b], QUERY)["events"][0]
        self.assertEqual(event["representative_entry_id"], 202)
        # 3) 同 tier：摘要更长者优先。
        a2 = _entry(204, "美国中期选举投票日观察", snippet="短", domain_tier="自媒体/UGC", **base)
        event = cluster_events([a, a2], QUERY)["events"][0]
        self.assertEqual(event["representative_entry_id"], 201)
        # 4) 同 tier 同摘要长度：取 id 小者。
        a3 = _entry(205, "美国中期选举投票日观察", snippet=a["snippet"], domain_tier="自媒体/UGC", **base)
        event = cluster_events([a, a3], QUERY, window_days=0)["events"][0]
        self.assertEqual(event["representative_entry_id"], 201)
        self.assertEqual(event["entry_ids"], [201, 205])
        # 代表原文与标题来自代表条目。
        self.assertEqual(event["snippet"], a["snippet"])
        self.assertEqual(event["title"], a["title"])

    def test_highest_risk_level_and_max_e_score(self):
        entries = [
            _entry(301, "美国中期选举结果出炉", risk_level="suspect", e_score=10.5),
            _entry(302, "美国中期选举结果出炉", risk_level="high", e_score=20.25),
            _entry(303, "美国中期选举结果出炉", risk_level="notice", e_score=15.0),
        ]
        event = cluster_events(entries, QUERY)["events"][0]
        self.assertEqual(event["entry_count"], 3)
        self.assertEqual(event["risk_level"], "high")
        self.assertAlmostEqual(event["e_score"], 20.25)
        # 顺序无关：重排输入结果一致。
        self.assertEqual(cluster_events(list(reversed(entries)), QUERY)["events"][0], event)

    def test_event_ids_assigned_by_smallest_member_id_not_input_order(self):
        entries = [
            _entry(50, "美国中期选举结果出炉", day="2026-11-04"),  # B 簇
            _entry(10, "美国中期选举将于11月3日举行", day="2026-11-01"),  # A 簇
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(
            [(e["event_id"], e["entry_ids"]) for e in result["events"]],
            [("EV1", [10]), ("EV2", [50])],
        )

    def test_fields_have_contract_types(self):
        entries = [_entry(1, "甲乙丙丁", day="2026-01-01", e_score="12.5")]
        event = cluster_events(entries, QUERY)["events"][0]
        expected_keys = {
            "event_id", "title", "event_stage", "time_range", "entry_ids",
            "representative_entry_id", "sources", "entry_count", "source_count",
            "risk_level", "e_score", "snippet", "method", "reasons",
        }
        self.assertTrue(expected_keys.issubset(set(event)))
        self.assertEqual(event["event_id"], "EV1")
        self.assertIsInstance(event["entry_ids"], list)
        self.assertIsInstance(event["sources"], list)
        self.assertEqual(event["sources"][0]["entry_id"], 1)
        self.assertEqual(event["sources"][0]["tier_rank"], 2)  # 一般门户媒体
        self.assertEqual(event["entry_count"], 1)
        self.assertEqual(event["source_count"], 1)
        self.assertAlmostEqual(event["e_score"], 12.5)
        self.assertEqual(event["method"], "rule_v1")
        self.assertEqual(event["reasons"], ["stage=other", "window_days<=30", "singleton"])

    def test_missing_optional_fields_do_not_crash(self):
        entries = [
            {"id": 1, "title": "甲乙丙丁", "snippet": "有内容的摘要", "discovered_at": "2026-01-01"},
            {"id": 2, "title": "乙丙丁戊", "snippet": "有内容的摘要", "discovered_at": "2026-01-02"},
        ]
        result = cluster_events(entries, QUERY)
        self.assertEqual(_member_ids(result), [[1, 2]])
        event = result["events"][0]
        self.assertEqual(event["sources"][0]["domain"], "")  # 无 url/domain 时留空，不抛
        self.assertEqual(event["risk_level"], "")
        self.assertEqual(event["e_score"], 0.0)

    def test_input_not_mutated(self):
        entries = _scan31_entries()
        snapshot = copy.deepcopy(entries)
        cluster_events(entries, QUERY)
        self.assertEqual(entries, snapshot)


if __name__ == "__main__":
    unittest.main()
