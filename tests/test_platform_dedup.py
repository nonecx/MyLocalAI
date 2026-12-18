# -*- coding: utf-8 -*-
"""候选归一化与去重测试（P2）：URL 去重键、批内去重、标题指纹近似去重。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.platform.candidates import (FeedCandidate,  # noqa: E402
                                           candidate_from_search_result,
                                           dedup_candidates, near_duplicate,
                                           url_dedup_key)


class _ObjResult:
    """模拟检索层的 SearchResult（属性形状，非 dict）。"""

    def __init__(self, url, title, snippet="", date=None, domain_tier=""):
        self.url = url
        self.title = title
        self.snippet = snippet
        self.date = date
        self.domain_tier = domain_tier


class TestUrlDedupKey(unittest.TestCase):
    def test_same_url_variants_share_key(self):
        base = "https://News.Example.com/a/b"
        for variant in ("https://news.example.com/a/b",
                        "https://news.example.com/a/b/",
                        "https://news.example.com/a/b#section",
                        "https://news.example.com/a/b?utm_source=x"):
            self.assertEqual(url_dedup_key(variant), url_dedup_key(base), variant)

    def test_tracking_params_are_stripped(self):
        """只剥跟踪/归因白名单：utm_*、spm、from、share_*、scene、fbclid、gclid 等。"""
        base = "https://news.example.com/a/b"
        for suffix in (
                "?utm_source=x&utm_medium=y&utm_campaign=z",
                "?utm_term=t&utm_content=c&utm_id=i",
                "?spm=a1.b2.c3",
                "?from=timeline",
                "?share_token=abc&share_source=wechat",
                "?scene=1",
                "?fbclid=IwARxyz",
                "?gclid=abc123",
                "?UTM_Source=x",
                "?utm_source=x&spm=s&from=f",
        ):
            self.assertEqual(url_dedup_key(base + suffix), url_dedup_key(base), suffix)

    def test_baijiahao_article_id_kept_distinct(self):
        """百家号 /s?id=... 是文章身份：不同 id 不得误合并；跟踪参数仍剥。"""
        a = url_dedup_key("https://baijiahao.baidu.com/s?id=1&wfr=spider")
        b = url_dedup_key("https://baijiahao.baidu.com/s?id=2&wfr=spider")
        self.assertNotEqual(a, b)
        self.assertEqual(url_dedup_key("https://baijiahao.baidu.com/s?id=1&utm_source=x"),
                         url_dedup_key("https://baijiahao.baidu.com/s?id=1"))
        # 参数顺序无关、来源归因参数（wfr=spider）不影响身份
        self.assertEqual(url_dedup_key("https://baijiahao.baidu.com/s?id=1&wfr=spider"),
                         url_dedup_key("https://baijiahao.baidu.com/s?wfr=spider&id=1"))

    def test_wechat_identity_params_kept_distinct(self):
        """公众号文章身份 __biz/mid/idx/sn/chksm：任一不同即不同键；分享参数不改变键。"""
        base = "https://mp.weixin.qq.com/s?__biz=MzA&mid=1&idx=1&sn=aaa&chksm=xxx"
        self.assertNotEqual(url_dedup_key(base),
                            url_dedup_key("https://mp.weixin.qq.com/s?__biz=MzA&mid=1&idx=1&sn=bbb&chksm=xxx"))
        self.assertNotEqual(url_dedup_key(base),
                            url_dedup_key("https://mp.weixin.qq.com/s?__biz=MzA&mid=2&idx=1&sn=aaa&chksm=xxx"))
        self.assertNotEqual(url_dedup_key(base),
                            url_dedup_key("https://mp.weixin.qq.com/s?__biz=MzB&mid=1&idx=1&sn=aaa&chksm=xxx"))
        shared = ("https://mp.weixin.qq.com/s?sn=aaa&idx=1&chksm=xxx&mid=1&__biz=MzA"
                  "&scene=1&from=groupmessage&isappinstalled=0#wechat_redirect")
        self.assertEqual(url_dedup_key(base), url_dedup_key(shared))

    def test_query_params_sorted_and_reencoded(self):
        self.assertEqual(url_dedup_key("https://a.example.com/p?b=2&a=1"),
                         url_dedup_key("https://a.example.com/p?a=1&b=2"))
        self.assertEqual(url_dedup_key("https://a.example.com/p?id=7&id=8"),
                         url_dedup_key("https://a.example.com/p?id=7&id=8&utm_source=x"))
        self.assertNotEqual(url_dedup_key("https://a.example.com/p?id=7&id=8"),
                            url_dedup_key("https://a.example.com/p?id=7&id=9"))

    def test_non_tracking_query_params_are_preserved(self):
        """白名单外的参数（分页/内容身份等）一律保留，不能一刀切丢 query。"""
        self.assertNotEqual(url_dedup_key("https://a.example.com/list?page=1"),
                            url_dedup_key("https://a.example.com/list?page=2"))
        self.assertNotEqual(url_dedup_key("https://a.example.com/p?id=1"),
                            url_dedup_key("https://a.example.com/p?id=2"))
        self.assertNotEqual(url_dedup_key("https://a.example.com/p?id=1"),
                            url_dedup_key("https://a.example.com/p"))
        self.assertNotEqual(url_dedup_key("https://a.example.com/p?doc=abc"),
                            url_dedup_key("https://a.example.com/p?doc=abd"))

    def test_blank_query_values_and_fragment(self):
        base = url_dedup_key("https://a.example.com/p?id=1")
        self.assertEqual(url_dedup_key("https://a.example.com/p?id=1&utm_source="), base)
        self.assertEqual(url_dedup_key("https://a.example.com/p?id=1&"), base)
        self.assertEqual(url_dedup_key("https://a.example.com/p?id=1#comments"), base)
        self.assertEqual(url_dedup_key("https://a.example.com/p?id=1&utm_source=x#comments"), base)
        # 根路径与尾斜杠
        self.assertEqual(url_dedup_key("https://a.example.com"), url_dedup_key("https://a.example.com/"))
        self.assertEqual(url_dedup_key("https://a.example.com/?utm_source=x"),
                         url_dedup_key("https://a.example.com/"))

    def test_different_paths_differ(self):
        self.assertNotEqual(url_dedup_key("https://a.example.com/1"),
                            url_dedup_key("https://a.example.com/2"))

    def test_garbage_url_does_not_raise(self):
        self.assertIsInstance(url_dedup_key(""), str)
        self.assertIsInstance(url_dedup_key(None), str)
        self.assertIsInstance(url_dedup_key("::::"), str)


class TestCandidateFromSearchResult(unittest.TestCase):
    def test_dict_shape(self):
        c = candidate_from_search_result(
            {"url": "https://gov.example.com/1", "title": "标题", "snippet": "摘要",
             "date": "2026-11-20", "domain_tier": "官方权威"})
        self.assertEqual((c.title, c.domain, c.domain_tier, c.published_at),
                         ("标题", "gov.example.com", "官方权威", "2026-11-20"))

    def test_object_shape_with_tier_fallback(self):
        c = candidate_from_search_result(
            _ObjResult("https://www.gov.cn/x.htm", "标题", "摘要"))
        # normalize_host 剥 www：域名取注册域名口径
        self.assertEqual(c.domain, "gov.cn")
        self.assertTrue(c.domain_tier)          # 无档位时 classify_domain 补

    def test_bad_url_returns_none(self):
        self.assertIsNone(candidate_from_search_result({"url": "", "title": "t"}))
        self.assertIsNone(candidate_from_search_result({"url": "ftp://x", "title": "t"}))
        self.assertIsNone(candidate_from_search_result({"title": "no url"}))


class TestDedupCandidates(unittest.TestCase):
    def _c(self, url, title="t"):
        return FeedCandidate(title=title, url=url)

    def test_keeps_first_occurrence_order(self):
        out = dedup_candidates([self._c("https://a.example.com/1", "一"),
                                self._c("https://a.example.com/2", "二"),
                                self._c("https://a.example.com/1/", "重复"),
                                None])
        self.assertEqual([c.title for c in out], ["一", "二"])

    def test_empty_and_none_safe(self):
        self.assertEqual(dedup_candidates([]), [])
        self.assertEqual(dedup_candidates(None), [])

    def test_identity_query_articles_are_not_dropped(self):
        """同一批里不同 id 的百家号/公众号文章不再被静默丢成 1 条。"""
        out = dedup_candidates([
            self._c("https://baijiahao.baidu.com/s?id=1&utm_source=x", "百家号一"),
            self._c("https://baijiahao.baidu.com/s?id=1", "百家号一(重复链接)"),
            self._c("https://baijiahao.baidu.com/s?id=2", "百家号二"),
            self._c("https://mp.weixin.qq.com/s?__biz=MzA&mid=1&idx=1&sn=aaa", "公众号一"),
            self._c("https://mp.weixin.qq.com/s?__biz=MzA&mid=1&idx=1&sn=bbb&scene=1", "公众号二"),
        ])
        self.assertEqual([c.title for c in out],
                         ["百家号一", "百家号二", "公众号一", "公众号二"])

    def test_tracking_variant_same_article_deduped(self):
        out = dedup_candidates([
            self._c("https://news.example.com/a/b?utm_source=x", "一"),
            self._c("https://news.example.com/a/b?from=timeline&spm=abc", "重复"),
            self._c("https://news.example.com/a/b#top", "重复"),
        ])
        self.assertEqual([c.title for c in out], ["一"])


class TestNearDuplicate(unittest.TestCase):
    def test_reposted_story_detected(self):
        # 归一化（剥"网传"引导词、去标点）后两条标题逐字相同 → 相似度 1.0，
        # 这正是指纹去重的目的：同一事件换引导词/标点必须判为同一事件。
        a = FeedCandidate(title="某市自来水检测异常 官方通报排除投毒可能",
                          url="https://a.example.com/1")
        b = FeedCandidate(title="网传某市自来水检测异常，官方通报排除投毒可能",
                          url="https://b.example.com/2")
        self.assertTrue(near_duplicate(a, [b], 0.72))
        self.assertTrue(near_duplicate(a, [b], 1.0))

    def test_different_stories_not_flagged(self):
        a = FeedCandidate(title="甲地明天举办音乐节", url="https://a.example.com/1")
        b = FeedCandidate(title="乙公司发布新款新能源汽车", url="https://b.example.com/2")
        self.assertFalse(near_duplicate(a, [b], 0.72))
        self.assertFalse(near_duplicate(a, [b], 0.99))

    def test_empty_title_never_matches(self):
        a = FeedCandidate(title="", url="https://a.example.com/1")
        b = FeedCandidate(title="", url="https://b.example.com/2")
        self.assertFalse(near_duplicate(a, [b], 0.0))

    def test_bad_threshold_does_not_raise(self):
        a = FeedCandidate(title="同一事件的不同报道标题", url="https://a.example.com/1")
        b = FeedCandidate(title="同一事件的不同报道标题", url="https://b.example.com/2")
        self.assertTrue(near_duplicate(a, [b], "abc"))    # 坏阈值按 0，全等即命中
        self.assertTrue(near_duplicate(a, [b], None))

    def test_self_excluded(self):
        a = FeedCandidate(title="某标题", url="https://a.example.com/1")
        self.assertFalse(near_duplicate(a, [a], 1.0))


if __name__ == "__main__":
    unittest.main(verbosity=2)
