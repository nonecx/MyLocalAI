# -*- coding: utf-8 -*-
"""头条搜索后备源回归（2026-12-19）。

背景：360 主源会间歇性返回验证码并冷却 1800 秒，百度稳定 302 跳 wappass；
只有网页源时平台巡查会连续多轮 0 候选。本文件锁定：
  ① /search/jump 两层跳转链接可还原为真实文章 URL，非 http(s) 链接丢弃；
  ② 标题/摘要/日期解析不依赖真实网络（纯 HTML fixture）；
  ③ 360 被拦截 + 百度 302 时，search_all 仍能通过头条拿到候选（partial）；
  ④ 头条自身 403/验证页走共享冷却，冷却期内零外发；
  ⑤ 默认网页源装配含头条，且可用 RUMOR_SEARCH_BACKENDS 显式关闭。
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.retrieval import search as search_mod  # noqa: E402

#: 2026-12-19 04:17:35 +08:00（头条卡片 createTime）。
_CREATE_TIME = "1797625055"

_TITLE_1 = (
    '<div class="l-view block l-text line-clamp-1 color-darker font-medium '
    'l-header l-card-title h3" role="text">'
    '<a href="/search/jump?aid=1455&amp;url=https%3A%2F%2Farticle.zlink.toutiao.com'
    '%2FJ4dQM%3Falert%3D0%26h5_url%3Dhttps%253A%252F%252Ftoutiao.com%252Fgroup'
    '%252F7720740566891299368%252F%253Fchannel%253D" role="text">'
    '语音AI迈向全双工时代!OpenAI推出<em>GPT-Live-1.2</em></a></div>'
)
_SNIPPET_1 = (
    '<a href="/search/jump?aid=1455"><div class="l-view block l-text '
    'line-clamp-2 color-dark l-paragraph mt-8 t2" role="text">'
    '美东时间12月18日周五，OpenAI宣布推出新一代语音模型<em>GPT-Live-1.2</em>，'
    '将实时视频能力引入ChatGPT语音对话。</div></a>'
)

_SAMPLE_PAGE = (
    '<html><body>'
    '<div data-log-click="{&quot;event&quot;:&quot;search_result_show&quot;,'
    '&quot;createTime&quot;:&quot;' + _CREATE_TIME + '&quot;}">'
    '<div class="l-view block l-card my-4 py-16 px-16 l-card-bg relative">'
    + _TITLE_1 + _SNIPPET_1 +
    '</div></div>'
    '<div data-log-click="{&quot;createTime&quot;:&quot;1797635410&quot;}">'
    '<div class="l-view block l-card my-4 py-16 px-16 l-card-bg relative">'
    '<div class="l-view block l-text line-clamp-1 l-card-title h3" role="text">'
    '<a href="https://www.example.com/news/2" role="text">第二条<em>结果</em></a>'
    '</div>'
    '<div class="l-view block l-text line-clamp-2 l-paragraph mt-8 t2" role="text">'
    '第二条摘要，发布时间 2026年12月18日。</div>'
    '</div></div>'
    '</body></html>'
)


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = "", headers: dict = None) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


def _reset_state() -> None:
    search_mod.reset_resilience_state()
    search_mod._QUERY_CACHE.clear()
    search_mod._SOURCE_SETTINGS.clear()
    search_mod.BaiduProvider._degraded_until = 0.0


class _ToutiaoTestBase(unittest.TestCase):
    def setUp(self) -> None:
        _reset_state()
        self.addCleanup(_reset_state)


class ToutiaoParseTests(_ToutiaoTestBase):
    def test_parse_unwraps_jump_link_and_keeps_fields(self):
        results = search_mod.ToutiaoProvider().parse(_SAMPLE_PAGE)
        self.assertEqual(len(results), 2)
        first = results[0]
        self.assertEqual(first.engine, "toutiao")
        self.assertEqual(first.rank, 1)
        self.assertEqual(first.url,
                         "https://toutiao.com/group/7720740566891299368/?channel=")
        self.assertNotIn("<em>", first.title)
        self.assertIn("GPT-Live-1.2", first.title)
        self.assertIn("OpenAI宣布推出", first.snippet)
        self.assertEqual(first.date, "2026-12-19")
        self.assertEqual(first.domain_tier, "自媒体/UGC")

        second = results[1]
        self.assertEqual(second.url, "https://www.example.com/news/2")
        self.assertEqual(second.title, "第二条结果")
        # createTime 优先级高于摘要里的日期（第二条 createTime 折算为 12-19）。
        self.assertEqual(second.date, "2026-12-19")
        self.assertEqual(second.rank, 2)

    def test_resolve_url_rejects_non_http_targets(self):
        resolve = search_mod.ToutiaoProvider._resolve_url
        self.assertEqual(resolve("javascript:alert(1)"), "")
        self.assertEqual(resolve("/search/jump?url=javascript%3Aalert(1)"), "")
        self.assertEqual(resolve("/search/jump?url=ftp%3A%2F%2Fexample.com%2Fa"), "")
        # 外层 url 是 http 且内层 h5_url 非法时，退到外层 http 链接而不是丢弃或放行非 http。
        href = ("/search/jump?url="
                "https%3A%2F%2Farticle.zlink.toutiao.com%2Fabc%3Fh5_url%3Djavascript%253Aalert(1)")
        self.assertEqual(resolve(href), "https://article.zlink.toutiao.com/abc?h5_url=javascript:alert(1)")

    def test_parse_bad_or_empty_page_returns_empty_not_raise(self):
        provider = search_mod.ToutiaoProvider()
        self.assertEqual(provider.parse(""), [])
        self.assertEqual(provider.parse("<html><body>暂无结果</body></html>"), [])


class ToutiaoSearchTests(_ToutiaoTestBase):
    def test_search_success_returns_candidates(self):
        with mock.patch.object(search_mod.requests, "get",
                               return_value=FakeResponse(200, _SAMPLE_PAGE)):
            results, err = search_mod.ToutiaoProvider().search("GPT-Live-1.2", k=8)
        self.assertIsNone(err)
        self.assertEqual([r.url for r in results][0],
                         "https://toutiao.com/group/7720740566891299368/?channel=")
        self.assertEqual(len(results), 2)

    def test_search_403_blocks_and_enters_cooldown(self):
        with mock.patch.object(search_mod.requests, "get",
                               return_value=FakeResponse(403, "<html>captcha</html>")):
            results, err = search_mod.ToutiaoProvider().search("q")
        self.assertEqual(results, [])
        self.assertIn("captcha", err)
        self.assertTrue(search_mod.source_cooldown("toutiao")["active"])

    def test_search_verification_page_without_results_blocks(self):
        page = "<html><body><h1>安全验证</h1><p>请完成人机验证</p></body></html>"
        with mock.patch.object(search_mod.requests, "get",
                               return_value=FakeResponse(200, page)):
            results, err = search_mod.ToutiaoProvider().search("q")
        self.assertEqual(results, [])
        self.assertIn("验证", err)
        self.assertTrue(search_mod.source_cooldown("toutiao")["active"])

    def test_search_http_500_and_network_error_do_not_raise(self):
        with mock.patch.object(search_mod.requests, "get",
                               return_value=FakeResponse(500, "oops")):
            results, err = search_mod.ToutiaoProvider().search("q")
        self.assertEqual(results, [])
        self.assertIn("HTTP 500", err)

        with mock.patch.object(search_mod.requests, "get",
                               side_effect=search_mod.requests.Timeout("t")):
            results, err = search_mod.ToutiaoProvider().search("q")
        self.assertEqual(results, [])
        self.assertIn("Timeout", err)

    def test_cooldown_prevents_http(self):
        search_mod.mark_source_blocked("toutiao", "人机验证页（captcha）", seconds=60)
        with mock.patch.object(search_mod.requests, "get",
                               side_effect=AssertionError("冷却期内不应外发")):
            results, err = search_mod.ToutiaoProvider().search("q")
        self.assertEqual(results, [])
        self.assertIn("冷却", err)

    def test_360_blocked_baidu_302_still_returns_toutiao_candidates(self):
        """复现 2026-12-19 故障链：360 验证码 + 百度 302 → 仍须有候选。"""
        def fake_get(url, **kwargs):
            if "so.com" in url:
                return FakeResponse(200, "<html><body><div id='captcha'>人机验证</div></body></html>")
            if "toutiao.com" in url:
                return FakeResponse(200, _SAMPLE_PAGE)
            if "baidu.com" in url:
                return FakeResponse(302, "", headers={"Location": "https://wappass.baidu.com/?x"})
            raise AssertionError("未预期请求: " + str(url))

        providers = [search_mod.So360Provider(), search_mod.ToutiaoProvider(),
                     search_mod.BaiduProvider()]
        with mock.patch.object(search_mod.requests, "get", side_effect=fake_get):
            out = search_mod.search_all("GPT-Live-1.2", k=8, providers=providers)
        self.assertTrue(out["results"], "头条后备源必须返回候选")
        self.assertEqual(out["results"][0].engine, "toutiao")
        self.assertEqual(out["status"], "partial")
        self.assertTrue(out["degraded"])
        self.assertTrue(out["engines"]["360"]["blocked"])
        self.assertTrue(out["engines"]["toutiao"]["ok"])
        self.assertEqual(out["engines"]["toutiao"]["count"], 2)
        self.assertIn("部分检索源不可用", out["degraded_reason"])


class ToutiaoAssemblyTests(_ToutiaoTestBase):
    def test_default_assembly_includes_toutiao(self):
        with mock.patch.object(search_mod, "_SEARCH_SOURCES_PATH",
                               str(Path(self._tmpdir()) / "missing.json")), \
                mock.patch.dict(os.environ, {"BING_SEARCH_API_KEY": "",
                                             "BOCHA_API_KEY": ""}) as env:
            env.pop("RUMOR_SEARCH_BACKENDS", None)
            env.pop("RUMOR_SEARCH_API_URL", None)
            providers = search_mod.default_providers()
        self.assertEqual([type(p).__name__ for p in providers],
                         ["So360Provider", "ToutiaoProvider", "BaiduProvider"])

    def test_env_can_disable_toutiao(self):
        with mock.patch.object(search_mod, "_SEARCH_SOURCES_PATH",
                               str(Path(self._tmpdir()) / "missing.json")), \
                mock.patch.dict(os.environ, {
                    "RUMOR_SEARCH_BACKENDS": "so360,baidu",
                    "BING_SEARCH_API_KEY": "", "BOCHA_API_KEY": ""}):
            providers = search_mod.default_providers()
        self.assertEqual([type(p).__name__ for p in providers],
                         ["So360Provider", "BaiduProvider"])

    def _tmpdir(self) -> str:
        import tempfile
        tmp = tempfile.mkdtemp(prefix="toutiao-src-")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        return tmp


if __name__ == "__main__":
    unittest.main()
