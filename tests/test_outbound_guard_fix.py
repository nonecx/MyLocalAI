# -*- coding: utf-8 -*-
"""外发安全定向回归（修复计划 2026-12-06：阶段 0.4 / 0.5 / 1.1）。

覆盖四项硬性验收：
  - **BUG-03**：平台信息源试运行（/test 与 alias 两条路由）在发请求前校验
    public-search 外部授权；未授权 0 次 HTTP、API 返回明确中文拒绝（403，不 500、
    不静默成功）；provider 侧同类门兜底。
  - **BUG-04**：PlatformRunner 每轮刷新偏好、每个外发点前复核；撤权立即生效
    （含中途撤权停止后续外发）；偏好读取异常 fail-closed（不沿用构造快照）。
  - **BUG-12**：逐跳 SSRF（不自动跟随重定向 + 每跳 scheme/公网主机校验 + 跳数
    上限 3 + 流式累计硬字节上限立即停止 + Content-Length 仅提前拒绝 + 所有路径
    finally 关闭响应），覆盖 retrieval.search 的 fetch_article/_safe_fetch 与
    platform.sources 的 RSS/page 两条抓取路径。
  - **BUG-09/10/11**：scheduler 每轮扫描前重读 enabled（关闭后跨 interval 不再
    扫描、重开后恢复）；手动触发起线程前原子占位（重复/并发只有一个 started）；
    自动开关关闭时手动巡检仍可用。

全部离线：requests.get 一律 mock（0 真实网络）；主机校验用 IP 字面量或 patch；
临时 SQLite + 临时偏好文件；不消耗任何真实配额。

运行：
    .venv\\Scripts\\python.exe -X utf8 -m unittest discover -s tests -p "test_outbound_guard_fix.py" -v
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.core.privacy import (current_preferences,  # noqa: E402
                                    invalidate_preferences_cache)
from mylocalai.dossier.service import DossierService  # noqa: E402
from mylocalai.dossier.store import DossierStore  # noqa: E402
from mylocalai.platform.candidates import FeedCandidate  # noqa: E402
from mylocalai.platform.runner import PlatformRunner  # noqa: E402
from mylocalai.platform.scheduler import PlatformScheduler  # noqa: E402
from mylocalai.platform.sources import (PatrolSourceProvider,  # noqa: E402
                                        ProviderResult, RssDiscoveryProvider)
from mylocalai.platform.store import PlatformStore  # noqa: E402
from mylocalai.retrieval import search as search_mod  # noqa: E402

# ---------------------------------------------------------------------------
# 公共夹具：临时偏好文件（授权 / 未授权）、假响应、页面与 RSS fixture
# ---------------------------------------------------------------------------

#: 已授权 public-search 的偏好；词表与 core.privacy 校验口径一致。
AUTHORIZED_PREFS = {
    "schema_version": 1,
    "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
    "save_enabled": {"results": False, "raw_input": False, "external_cache": False},
    "external_processing_enabled": True,
    "external_processing_providers": ["public-search"],
}
UNAUTHORIZED_PREFS = dict(AUTHORIZED_PREFS,
                          external_processing_enabled=False,
                          external_processing_providers=[])

PAGE_FIXTURE = """<html><body>
<a href="https://www.gov.cn/xinwen/2026-11/20/content_1.htm">某市自来水检测异常 官方通报排除投毒</a>
<a href="https://www.xinhuanet.com/2026-11/20/c_12345678.htm">自来水异味事件调查进展通报</a>
<a href="https://www.xinhuanet.com/2026-11/20/c_87654321.htm">财经简讯：股市今日小幅波动</a>
</body></html>"""

RSS_FIXTURE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>测试源</title>
<item><title>某市自来水检测异常 官方通报排除投毒</title>
<link>https://news.example.com/a1</link>
<description>通报称检测数据正常，网民反映的异味系管道检修。</description></item>
</channel></rss>"""

#: 正文 ≥ _FETCH_MIN_TEXT（200）的可靠档位页面，走通 fetch_article 成功路径。
ARTICLE_HTML = ("<html><head><title>官方通报</title></head><body><p>"
                + "自来水检测数据正常，管网检修期间水质监测结果已公开。" * 12
                + "</p></body></html>")


class _FakeResp:
    """requests 响应替身：headers / iter_content / close 全可控。

    chunks=None 时以 content 整块产出；给出 chunks 时按块产出（测流式上限）。
    iter_raises 可让读体阶段抛 requests 异常（测异常路径关闭响应）。
    """

    def __init__(self, status=200, content=b"", url="", headers=None,
                 chunks=None, iter_raises=None):
        self.status_code = status
        self.content = content
        self.url = url
        self.headers = dict(headers or {})
        self._chunks = list(chunks) if chunks is not None else None
        self._iter_raises = iter_raises
        self.closed = False
        self.iter_calls = 0
        self.yielded = 0

    def iter_content(self, chunk_size=None):
        self.iter_calls += 1
        if self._chunks is None:
            self.yielded += 1
            yield self.content
            return
        for chunk in self._chunks:
            if self._iter_raises is not None:
                raise self._iter_raises
            self.yielded += 1
            yield chunk

    def close(self):
        self.closed = True


def _prefs(authorized=True):
    return dict(AUTHORIZED_PREFS) if authorized else dict(UNAUTHORIZED_PREFS)


class _PrefsFixture(unittest.TestCase):
    """把偏好路径指向临时文件（默认已授权），不依赖本机 data/ 下的真实偏好。"""

    authorized = True

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name)
        self.prefs_path = self.home / "privacy.json"
        self.write_prefs(self.authorized)
        patcher = mock.patch.dict(
            "os.environ",
            {"MYLOCALAI_PRIVACY_PREFERENCES_PATH": str(self.prefs_path)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(invalidate_preferences_cache)
        invalidate_preferences_cache()

    def write_prefs(self, authorized):
        self.prefs_path.write_text(json.dumps(_prefs(authorized)), encoding="utf-8")
        # 显式失效：不依赖文件系统 mtime 精度，翻转立即对下一读生效。
        invalidate_preferences_cache(self.prefs_path)


def _public_hosts(*allowed):
    """主机校验替身：只有给定域名放行（避免测试期真实 DNS 解析）。"""
    return mock.patch("mylocalai.retrieval.search._host_is_public",
                      side_effect=lambda host: host in allowed)


def _fake_get_target():
    """抓取层统一从 retrieval.search 的 requests 模块发请求。"""
    return mock.patch("mylocalai.retrieval.search.requests.get")


# ---------------------------------------------------------------------------
# BUG-12：逐跳 SSRF / 硬读取上限 / 响应关闭 —— retrieval.search 路径
# ---------------------------------------------------------------------------


class TestHostIsPublicIpv6Equivalents(unittest.TestCase):
    """公网判定口径：环回/私网/链路本地/保留/多播/0.0.0.0/IPv6 等价段全拒。

    全部用 IP 字面量，不做 DNS 解析（零网络）。
    """

    def test_private_and_special_ranges_rejected(self):
        for host in ("127.0.0.1", "127.1.2.3", "10.0.0.1", "172.16.0.1",
                     "192.168.1.1", "169.254.1.1", "0.0.0.0", "100.64.0.1",
                     "192.0.2.5", "198.18.0.1", "224.0.0.1", "255.255.255.255"):
            self.assertFalse(search_mod._host_is_public(host), host)

    def test_ipv6_equivalents_rejected(self):
        for host in ("::1", "::", "fe80::1", "fc00::1", "ff02::1",
                     "2001:db8::1"):
            self.assertFalse(search_mod._host_is_public(host), host)

    def test_ipv4_mapped_ipv6_uses_ipv4_verdict(self):
        # ::ffff:127.0.0.1 是 IPv4-mapped 的环回：必须拒（不能只看 IPv6 位）。
        self.assertFalse(search_mod._host_is_public("::ffff:127.0.0.1"))
        self.assertFalse(search_mod._host_is_public("::ffff:10.0.0.1"))
        # 映射到公网 IPv4 的地址按其 IPv4 判定放行。
        self.assertTrue(search_mod._host_is_public("::ffff:8.8.8.8"))
        self.assertTrue(search_mod._host_is_public("8.8.8.8"))

    def test_empty_and_garbage_rejected(self):
        import socket as _socket

        for host in ("", "   "):
            self.assertFalse(search_mod._host_is_public(host), repr(host))
        # 不可解析主机名：patch 掉解析，避免测试期真实 DNS 查询（零网络）。
        with mock.patch("mylocalai.retrieval.search.socket.getaddrinfo",
                        side_effect=_socket.gaierror("no dns")):
            self.assertFalse(search_mod._host_is_public("unresolvable.invalid"))


class TestSafeFetchRedirects(_PrefsFixture):
    """_safe_fetch：不自动跟随重定向、逐跳校验、跳数上限、响应关闭。"""

    def test_redirect_to_loopback_rejected_without_following(self):
        first = _FakeResp(status=302,
                          headers={"Location": "http://127.0.0.1:8000/admin"})
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = first
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertEqual(out.error, "host_not_public")
        self.assertEqual(get.call_count, 1, "私网重定向目标不得再发请求")
        self.assertTrue(first.closed, "重定向路径也必须关闭响应")

    def test_redirect_to_private_hostname_resolved_private_rejected(self):
        first = _FakeResp(status=301,
                          headers={"Location": "http://intranet.internal/secret"})
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = first
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertEqual(out.error, "host_not_public")
        self.assertEqual(get.call_count, 1)

    def test_redirect_chain_capped_at_three_hops(self):
        responses = [_FakeResp(status=302,
                               headers={"Location": f"https://www.gov.cn/hop{i}"})
                     for i in range(6)]
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.side_effect = responses
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertEqual(out.error, "too_many_redirects")
        # 初始 + 3 跳 = 4 次请求；第 4 个重定向触发上限，不再跟。
        self.assertEqual(get.call_count, 4)
        self.assertTrue(all(r.closed for r in responses[:4]),
                        "每个已取响应都要关闭")
        self.assertFalse(responses[4].closed, "未发请求的响应不应被触碰")

    def test_redirect_without_location_is_error(self):
        resp = _FakeResp(status=302)
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertEqual(out.error, "http_302")
        self.assertTrue(resp.closed)

    def test_allow_redirects_false_is_passed(self):
        resp = _FakeResp(content=ARTICLE_HTML.encode("utf-8"))
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            search_mod._safe_fetch("https://www.gov.cn/a")
        _, kwargs = get.call_args
        self.assertIs(kwargs.get("allow_redirects"), False,
                      "必须显式关闭自动跟随重定向")


class TestSafeFetchByteLimit(_PrefsFixture):
    """硬读取上限：Content-Length 只提前拒绝；流式累计超限立即停并关闭。"""

    def test_content_length_over_limit_rejects_before_reading(self):
        resp = _FakeResp(headers={"Content-Length": str(search_mod._FETCH_MAX_BYTES + 1)})
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertEqual(out.error, "too_large")
        self.assertEqual(resp.iter_calls, 0, "Content-Length 超限应在读体前拒绝")
        self.assertTrue(resp.closed)

    def test_streaming_cap_stops_immediately(self):
        # 每块 64KB；上限 600KB → 第 10 块累计 640KB 时立即停止。
        chunks = [b"x" * search_mod._FETCH_CHUNK_BYTES for _ in range(40)]
        resp = _FakeResp(chunks=chunks)
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertEqual(out.error, "too_large")
        self.assertEqual(resp.yielded, 10,
                         "累计到上限应立即停止，不能把 40 块读完")
        self.assertTrue(resp.closed)

    def test_missing_content_length_still_capped_by_actual_bytes(self):
        """没有/偏小的 Content-Length 不可信：仍按实际累计字节截断。"""
        resp = _FakeResp(headers={"Content-Length": "1"},
                         chunks=[b"y" * 50_000] * 20)
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertEqual(out.error, "too_large")
        self.assertLessEqual(resp.yielded, 13)
        self.assertTrue(resp.closed)

    def test_cancel_path_stops_and_closes(self):
        checked = {"n": 0}

        def cancel():
            checked["n"] += 1
            return checked["n"] >= 2

        resp = _FakeResp(chunks=[b"z" * 10] * 5)
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            out = search_mod._safe_fetch("https://www.gov.cn/a", cancel_check=cancel)
        self.assertFalse(out.ok)
        self.assertEqual(out.error, "cancelled")
        self.assertTrue(resp.closed, "取消路径必须关闭响应")

    def test_success_closes_response(self):
        resp = _FakeResp(content=ARTICLE_HTML.encode("utf-8"))
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertTrue(out.ok)
        self.assertTrue(out.body)
        self.assertTrue(resp.closed, "成功路径也必须关闭响应")

    def test_http_error_closes_response(self):
        resp = _FakeResp(status=500)
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertEqual(out.error, "http_500")
        self.assertTrue(resp.closed)

    def test_read_exception_closes_response(self):
        import requests as _requests

        resp = _FakeResp(chunks=[b"x" * 10] * 3,
                         iter_raises=_requests.ConnectionError("boom"))
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertIn("ConnectionError", out.error)
        self.assertTrue(resp.closed, "读体异常路径必须关闭响应")

    def test_request_exception_returns_error(self):
        import requests as _requests

        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.side_effect = _requests.Timeout("timeout")
            out = search_mod._safe_fetch("https://www.gov.cn/a")
        self.assertFalse(out.ok)
        self.assertIn("Timeout", out.error)


class TestFetchArticleGuards(_PrefsFixture):
    """fetch_article 端到端：非 http(s)/私网/不可抓档位在发请求前拒绝。"""

    def test_bad_scheme_and_private_literals_never_request(self):
        with _fake_get_target() as get:
            for url in ("ftp://www.gov.cn/x", "file:///etc/passwd",
                        "http://127.0.0.1/x", "http://10.0.0.1/x",
                        "http://[::1]/x", "http://[::ffff:127.0.0.1]/x",
                        "http://0.0.0.0/x"):
                self.assertIsNone(search_mod.fetch_article(url), url)
            get.assert_not_called()

    def test_redirect_to_loopback_yields_none(self):
        first = _FakeResp(status=302,
                          headers={"Location": "http://127.0.0.1:9000/secret"})
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = first
            self.assertIsNone(search_mod.fetch_article("https://www.gov.cn/a"))
        self.assertEqual(get.call_count, 1)
        self.assertTrue(first.closed)

    def test_success_returns_text_and_closes(self):
        resp = _FakeResp(content=ARTICLE_HTML.encode("utf-8"))
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            out = search_mod.fetch_article("https://www.gov.cn/a",
                                           return_html=True)
        self.assertEqual(out["url"], "https://www.gov.cn/a")
        self.assertEqual(out["final_url"], "https://www.gov.cn/a")
        self.assertIn("自来水", out["text"])
        self.assertIn("html", out)
        self.assertTrue(resp.closed)


# ---------------------------------------------------------------------------
# BUG-12：platform.sources 的 RSS / page 两条抓取路径
# ---------------------------------------------------------------------------


class TestSourcesFetchGuards(_PrefsFixture):
    """RSS/page 抓取复用逐跳安全层：私网重定向拒、超限即停、响应关闭。"""

    def _rss(self):
        return RssDiscoveryProvider([{"name": "测试源",
                                      "url": "https://feed.example.com/rss",
                                      "enabled": True}])

    def test_rss_redirect_to_loopback_rejected(self):
        first = _FakeResp(status=302,
                          headers={"Location": "http://127.0.0.1:8000/feed"})
        with _public_hosts("feed.example.com"), _fake_get_target() as get:
            get.return_value = first
            res = self._rss().discover("自来水", 5)
        self.assertTrue(res.degraded)
        self.assertIn("host_not_public", res.error)
        self.assertEqual(get.call_count, 1)
        self.assertTrue(first.closed)

    def test_rss_streaming_cap_rejects_and_closes(self):
        chunks = [b"x" * 64_000 for _ in range(40)]     # 上限 1MB → 第 16 块即停
        resp = _FakeResp(chunks=chunks)
        with _public_hosts("feed.example.com"), _fake_get_target() as get:
            get.return_value = resp
            res = self._rss().discover("自来水", 5)
        self.assertTrue(res.degraded)
        self.assertIn("too_large", res.error)
        self.assertLessEqual(resp.yielded, 16)
        self.assertTrue(resp.closed)

    def test_rss_content_length_rejected_before_read(self):
        resp = _FakeResp(headers={"Content-Length": "2000000"})
        with _public_hosts("feed.example.com"), _fake_get_target() as get:
            get.return_value = resp
            res = self._rss().discover("自来水", 5)
        self.assertIn("too_large", res.error)
        self.assertEqual(resp.iter_calls, 0)
        self.assertTrue(resp.closed)

    def test_page_redirect_to_private_rejected(self):
        provider = PatrolSourceProvider(object())
        first = _FakeResp(status=302,
                          headers={"Location": "http://192.168.1.10/admin"})
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = first
            res = provider.test_source(
                {"name": "内网页", "url": "https://www.gov.cn/list",
                 "kind": "page"}, "自来水", 5)
        self.assertTrue(res.degraded)
        self.assertIn("host_not_public", res.error)
        self.assertEqual(get.call_count, 1)
        self.assertTrue(first.closed)

    def test_page_streaming_cap_rejects_and_closes(self):
        provider = PatrolSourceProvider(object())
        chunks = [b"x" * 64_000 for _ in range(40)]     # 上限 600KB → 第 10 块即停
        resp = _FakeResp(chunks=chunks)
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            res = provider.test_source(
                {"name": "大页", "url": "https://www.gov.cn/list", "kind": "page"},
                "自来水", 5)
        self.assertTrue(res.degraded)
        self.assertIn("too_large", res.error)
        self.assertLessEqual(resp.yielded, 10)
        self.assertTrue(resp.closed)

    def test_page_success_path_closes_response(self):
        provider = PatrolSourceProvider(object())
        resp = _FakeResp(content=PAGE_FIXTURE.encode("utf-8"))
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp
            res = provider.test_source(
                {"name": "官方页", "url": "https://www.gov.cn/list", "kind": "page"},
                "自来水", 5)
        self.assertFalse(res.degraded)
        self.assertEqual(len(res.candidates), 2)
        self.assertTrue(resp.closed)


class TestSourcesAuthorizationGate(_PrefsFixture):
    """BUG-03 的 provider 侧兜底：未授权时试运行/RSS/page 零 HTTP。"""

    authorized = False

    def test_rss_unauthorized_zero_http(self):
        provider = RssDiscoveryProvider([{"name": "测试源",
                                          "url": "https://feed.example.com/rss",
                                          "enabled": True}])
        with _fake_get_target() as get:
            res = provider.discover("自来水", 5)
        self.assertTrue(res.degraded)
        self.assertIn("external_processing_not_authorized", res.error)
        get.assert_not_called()

    def test_page_test_source_unauthorized_zero_http(self):
        provider = PatrolSourceProvider(object())
        with _fake_get_target() as get:
            res = provider.test_source(
                {"name": "官方页", "url": "https://www.gov.cn/list", "kind": "page"},
                "自来水", 5)
        self.assertTrue(res.degraded)
        self.assertIn("external_processing_not_authorized", res.error)
        get.assert_not_called()

    def test_rss_test_source_unauthorized_zero_http(self):
        provider = PatrolSourceProvider(object())
        with _fake_get_target() as get:
            res = provider.test_source(
                {"name": "测试源", "url": "https://feed.example.com/rss",
                 "kind": "rss"}, "自来水", 5)
        self.assertTrue(res.degraded)
        self.assertIn("external_processing_not_authorized", res.error)
        get.assert_not_called()

    def test_authorization_flip_takes_effect_without_restart(self):
        """同一 provider 实例：先撤权（零 HTTP），再授权后下一抓取生效。"""
        provider = RssDiscoveryProvider([{"name": "测试源",
                                          "url": "https://feed.example.com/rss",
                                          "enabled": True}])
        with _fake_get_target() as get:
            first = provider.discover("自来水", 5)
        self.assertIn("external_processing_not_authorized", first.error)
        get.assert_not_called()

        self.write_prefs(True)
        resp = _FakeResp(content=RSS_FIXTURE.encode("utf-8"))
        with _public_hosts("feed.example.com"), _fake_get_target() as get:
            get.return_value = resp
            second = provider.discover("自来水", 5)
        self.assertEqual(get.call_count, 1)
        self.assertFalse(second.degraded)
        self.assertEqual(len(second.candidates), 1)


# ---------------------------------------------------------------------------
# BUG-03：平台 API 试运行授权门（/test 与 alias 两条路由）
# ---------------------------------------------------------------------------


class _ApiBase(_PrefsFixture):
    """最小 FastAPI app 挂 platform router + 临时 PlatformStore（与真 app 隔离）。"""

    @classmethod
    def setUpClass(cls):
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from mylocalai.web import platform_api
        except Exception as exc:  # noqa: BLE001  fastapi 缺失时整组跳过
            raise unittest.SkipTest(f"无法导入 platform_api: {type(exc).__name__}: {exc}")
        cls.platform_api = platform_api
        app = FastAPI()
        app.include_router(platform_api.router)
        cls.client = TestClient(app)

    def setUp(self):
        super().setUp()
        self.store = PlatformStore(self.home / "platform.db")
        self.addCleanup(self.store.close)
        self.platform_api.set_store(self.store)
        self.addCleanup(self.platform_api.set_store, None)

    def _add_page_source(self):
        return self.store.add_patrol_source(
            "官方页", "https://www.gov.cn/list", kind="page")


class TestSourceTestEndpointAuthorization(_ApiBase):
    """未授权：/test 与 alias 都返回明确中文拒绝（403），零 HTTP、不 500。"""

    authorized = False

    def test_test_route_returns_403_with_zero_http(self):
        sid = self._add_page_source()
        with _fake_get_target() as get:
            resp = self.client.post(f"/api/platform/sources/{sid}/test",
                                    json={"query": "自来水"})
        self.assertEqual(resp.status_code, 403)
        detail = resp.json().get("detail", "")
        self.assertIn("外部处理未授权", detail)
        self.assertIn("授权", detail)
        get.assert_not_called()

    def test_alias_route_returns_403_with_zero_http(self):
        sid = self._add_page_source()
        with _fake_get_target() as get:
            resp = self.client.post(f"/api/platform/sources/{sid}",
                                    json={"query": "自来水"})
        self.assertEqual(resp.status_code, 403)
        self.assertIn("外部处理未授权", resp.json().get("detail", ""))
        get.assert_not_called()

    def test_unknown_source_still_404_even_unauthorized(self):
        with _fake_get_target() as get:
            resp = self.client.post("/api/platform/sources/999/test", json={})
        self.assertEqual(resp.status_code, 404)
        get.assert_not_called()


class TestSourceTestEndpointAuthorized(_ApiBase):
    """授权后：同一路由走真实 provider + mock HTTP，成功且不 500。"""

    authorized = True

    def test_test_route_success_end_to_end(self):
        sid = self._add_page_source()
        resp_http = _FakeResp(content=PAGE_FIXTURE.encode("utf-8"))
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp_http
            resp = self.client.post(f"/api/platform/sources/{sid}/test",
                                    json={"query": "自来水"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["item_count"], 2)
        self.assertTrue(resp_http.closed)
        self.assertEqual(get.call_count, 1)

    def test_alias_route_success_end_to_end(self):
        sid = self._add_page_source()
        resp_http = _FakeResp(content=PAGE_FIXTURE.encode("utf-8"))
        with _public_hosts("www.gov.cn"), _fake_get_target() as get:
            get.return_value = resp_http
            resp = self.client.post(f"/api/platform/sources/{sid}",
                                    json={"query": "自来水"})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])


# ---------------------------------------------------------------------------
# BUG-04：PlatformRunner 实时偏好 / 外发前复核 / fail-closed
# ---------------------------------------------------------------------------

RUNNER_RULES = {
    "enabled": True,
    "scan_interval_s": 900,
    "max_queries_per_scan": 5,
    "max_candidates_per_query": 8,
    "screen": {"heat_screen_e": 40},
    "deep_verify": {"max_per_scan": 0, "deadline_s": 5},
    "dedup": {"fingerprint_threshold": 0.72},
    "risk": {
        "weights": {"heat": 0.4, "growth": 0.15, "breadth": 0.2, "rumor": 0.25},
        "breadth_full_sources": 10,
        "levels": {"suspect": 35, "high": 60, "urgent": 80},
        "floors": [],
    },
    "watch_queries": [],
    "rss_sources": [],
}


class _StubProvider:
    """记录 discover 调用的发现源桩（零网络）。"""

    name = "stub"

    def __init__(self, candidates=None, on_discover=None):
        self.candidates = list(candidates or [])
        self.on_discover = on_discover
        self.calls = []

    def discover(self, query, k, query_id=None):
        self.calls.append((query, query_id))
        if self.on_discover is not None:
            self.on_discover(query)
        return ProviderResult(candidates=self.candidates[:max(1, int(k))])


class _NoDomains:
    """领域模块替身：恒无领域（避免真实分类逻辑/LLM 依赖）。"""

    def resolve_domain(self, *args, **kwargs):
        return ("", "none")

    def domain_hints(self, domain):
        return None


class _StubReport:
    """报告技能替身：返回 None（本轮无报告），不触发任何 LLM 调用。"""

    def build(self, **kwargs):
        return None


def _candidate(title="某地进展通报", url="https://news.example.com/a1"):
    return FeedCandidate(title=title, url=url, snippet="", domain="news.example.com",
                         domain_tier="一般门户媒体", published_at="2026-11-20")


class _RunnerFixture(_PrefsFixture):
    authorized = True

    def setUp(self):
        super().setUp()
        self.db = self.home / "dossier.db"
        self.store = PlatformStore(self.db)
        self.addCleanup(self.store.close)

    def _runner(self, provider):
        dossiers = DossierService(store=DossierStore(self.db), privacy=None)
        self.addCleanup(dossiers.close)
        return PlatformRunner(store=self.store, rules=dict(RUNNER_RULES),
                              providers=[provider], dossiers=dossiers,
                              domains=_NoDomains(), report=_StubReport())


class TestRunnerRuntimeAuthorization(_RunnerFixture):
    """同一 Runner 跨轮：偏好翻转立即影响下一轮（不沿用构造时快照）。"""

    def test_revocation_between_rounds_blocks_next_scan(self):
        provider = _StubProvider([_candidate()])
        runner = self._runner(provider)
        first = runner.scan(queries=["话题甲"])
        self.assertEqual(first["status"], "completed")
        self.assertEqual(len(provider.calls), 1)

        self.write_prefs(False)                      # 用户撤权（不重启服务）
        second = runner.scan(queries=["话题乙"])
        self.assertEqual(second["status"], "skipped")
        self.assertIn("external_processing_not_authorized", second["error"])
        self.assertEqual(len(provider.calls), 1, "撤权后不得再进入发现源（零外发）")

        self.write_prefs(True)                       # 重新授权 → 下一轮恢复
        third = runner.scan(queries=["话题丙"])
        self.assertEqual(third["status"], "completed")
        self.assertEqual(len(provider.calls), 2)

    def test_constructed_unauthorized_then_authorized_runs_next_round(self):
        """反向场景：构造时未授权，之后授权——旧快照不得挡住新一轮。"""
        self.write_prefs(False)
        provider = _StubProvider([_candidate()])
        runner = self._runner(provider)
        self.assertEqual(runner.scan(queries=["话题"])["status"], "skipped")
        self.write_prefs(True)
        self.assertEqual(runner.scan(queries=["话题"])["status"], "completed")
        self.assertEqual(len(provider.calls), 1)

    def test_privacy_read_failure_fails_closed(self):
        provider = _StubProvider([_candidate()])
        runner = self._runner(provider)
        with mock.patch("mylocalai.platform.runner.current_preferences",
                        side_effect=RuntimeError("prefs unreadable")):
            summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["status"], "skipped")
        self.assertEqual(summary["error"], "privacy_check_failed")
        self.assertEqual(len(provider.calls), 0, "偏好读取异常一律拒绝，不默认放行")

    def test_revocation_mid_round_stops_further_outbound(self):
        provider = _StubProvider([_candidate()])

        def revoke_after_first(query):
            # 第一条监控词的发现完成后撤权：后续监控词不得再外发。
            self.write_prefs(False)

        provider.on_discover = revoke_after_first
        runner = self._runner(provider)
        summary = runner.scan(queries=["话题甲", "话题乙"])
        self.assertEqual(len(provider.calls), 1,
                         "中途撤权后不得再调用任何 provider")
        self.assertEqual(summary["error"], "external_processing_not_authorized")
        self.assertIn(summary["status"], ("partial", "skipped"))

    def test_injected_privacy_snapshot_still_works(self):
        """显式注入 privacy= 仍是"恒用注入快照"（契约 §1），不受文件翻转影响。"""
        from mylocalai.core.privacy import PrivacyPreferences

        provider = _StubProvider([_candidate()])
        dossiers = DossierService(store=DossierStore(self.db), privacy=None)
        self.addCleanup(dossiers.close)
        runner = PlatformRunner(
            store=self.store, rules=dict(RUNNER_RULES),
            privacy=PrivacyPreferences(AUTHORIZED_PREFS),
            providers=[provider], dossiers=dossiers,
            domains=_NoDomains(), report=_StubReport())
        self.write_prefs(False)                      # 即使文件撤权
        summary = runner.scan(queries=["话题"])
        self.assertEqual(summary["status"], "completed")   # 注入快照优先
        self.assertEqual(len(provider.calls), 1)


class TestPrivacySnapshotFreshness(_PrefsFixture):
    def test_current_preferences_sees_flip_immediately(self):
        """底层新鲜度机制（Lead 已落地）在本组里的行为印证。"""
        self.assertTrue(current_preferences().external_allowed("public-search"))
        self.write_prefs(False)
        self.assertFalse(current_preferences().external_allowed("public-search"))
        self.write_prefs(True)
        self.assertTrue(current_preferences().external_allowed("public-search"))


# ---------------------------------------------------------------------------
# BUG-09/10/11：调度器 enabled 边界与单飞
# ---------------------------------------------------------------------------

OK_SUMMARY = {"scan_id": 1, "status": "completed",
              "counters": {"queries": 1, "candidates": 1, "verified": 0,
                           "deduped": 0, "degraded": 0},
              "entries": [], "queries": [], "error": "", "warnings": []}

RULES_ON = ({"enabled": True, "scan_interval_s": 0}, [])
RULES_OFF = ({"enabled": False, "scan_interval_s": 0}, [])


class _RecordingRunner:
    def __init__(self, gate=None):
        self.gate = gate
        self.calls = []

    def scan(self, *, queries=None, cancel_check=None):
        self.calls.append(queries)
        if self.gate is not None:
            self.gate.wait(5.0)
        return dict(OK_SUMMARY)


def _wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class TestSchedulerEnabledBoundary(unittest.TestCase):
    """BUG-09/10：enabled 每轮扫描前重读；关闭后跨 interval 不再扫描；重开恢复。"""

    def test_disabled_after_start_stops_scanning_across_interval(self):
        from mylocalai.platform import scheduler as sched_mod

        state = {"enabled": True}
        runner = _RecordingRunner()

        def loader():
            return ({"enabled": state["enabled"], "scan_interval_s": 0}, [])

        with mock.patch.object(sched_mod, "_MIN_INTERVAL_S", 0):
            sched = PlatformScheduler(runner=runner, rules_loader=loader)
            self.assertTrue(sched.start())
            self.assertTrue(_wait_for(lambda: len(runner.calls) >= 1))

            state["enabled"] = False
            # 等关闭生效（可能在读开关前已起跑一轮）
            time.sleep(0.05)
            settled = len(runner.calls)
            time.sleep(0.2)                          # 跨多个 interval
            self.assertEqual(len(runner.calls), settled,
                             "enabled=false 后跨 interval 不得再扫描")

            state["enabled"] = True                  # 重新开启 → 下次检查恢复
            self.assertTrue(_wait_for(lambda: len(runner.calls) > settled),
                            "重新开启后应按下一次检查恢复扫描")
            self.assertTrue(sched.stop())

    def test_start_disabled_is_noop(self):
        runner = _RecordingRunner()
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_OFF)
        self.assertFalse(sched.start())
        time.sleep(0.1)
        self.assertEqual(runner.calls, [])

    def test_manual_trigger_available_when_auto_disabled(self):
        """自动开关关闭只停后台循环；手动巡检仍可用（外发授权门在 runner 内）。"""
        gate = threading.Event()
        runner = _RecordingRunner(gate=gate)
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_OFF)
        self.assertFalse(sched.start())              # 自动通道关闭
        self.assertTrue(sched.trigger_async())       # 手动入口仍可用
        gate.set()
        self.assertTrue(_wait_for(lambda: len(runner.calls) >= 1))
        self.assertTrue(_wait_for(lambda: not sched._scan_lock.locked()))
        self.assertEqual(sched.status()["last_scan"]["status"], "completed")


class TestSchedulerSingleFlight(unittest.TestCase):
    """BUG-11：起线程前原子占位；重复/并发触发只有一个 started=true。"""

    def test_duplicate_trigger_only_one_started(self):
        gate = threading.Event()
        runner = _RecordingRunner(gate=gate)
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        self.assertTrue(sched.trigger_async())
        self.assertFalse(sched.trigger_async(), "占位已持有：重复触发必须 false")
        self.assertFalse(sched.trigger_async())
        gate.set()
        self.assertTrue(_wait_for(lambda: not sched._scan_lock.locked()))
        self.assertEqual(len(runner.calls), 1)
        self.assertTrue(sched.trigger_async())       # 空闲后再次可触发
        self.assertTrue(_wait_for(lambda: not sched._scan_lock.locked()))

    def test_concurrent_trigger_exactly_one_started(self):
        gate = threading.Event()
        runner = _RecordingRunner(gate=gate)
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        results = []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def fire():
            barrier.wait(2.0)
            value = sched.trigger_async()
            with lock:
                results.append(value)

        threads = [threading.Thread(target=fire) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(2.0)
        self.assertEqual(sum(1 for v in results if v), 1,
                         f"并发触发只应有一个 started=true：{results}")
        gate.set()
        self.assertTrue(_wait_for(lambda: not sched._scan_lock.locked()))
        self.assertEqual(len(runner.calls), 1, "只应受理一次扫描")

    def test_lock_released_even_when_scan_raises(self):
        class Boom:
            def scan(self, *, queries=None, cancel_check=None):
                raise RuntimeError("boom")

        sched = PlatformScheduler(runner=Boom(), rules_loader=lambda: RULES_ON)
        self.assertTrue(sched.trigger_async())
        self.assertTrue(_wait_for(lambda: not sched._scan_lock.locked()))
        self.assertEqual(sched.status()["last_scan"]["status"], "failed")
        self.assertIn("boom", sched.status()["last_scan"]["error"])


class TestSchedulerManualScanRespectsRunnerGate(_RunnerFixture):
    """自动开关关闭时手动巡检仍可用，但仍受 runner 的实时授权门约束（零外发）。"""

    def test_manual_scan_when_auto_disabled_still_gated(self):
        self.write_prefs(False)                      # 未授权
        provider = _StubProvider([_candidate()])
        runner = self._runner(provider)
        sched = PlatformScheduler(runner=runner,
                                  rules_loader=lambda: ({"enabled": False}, []))
        self.assertFalse(sched.start())              # 自动通道关闭
        self.assertTrue(sched.trigger_async())       # 手动入口仍可用
        self.assertTrue(_wait_for(lambda: sched.status()["last_scan"] != {}))
        self.assertTrue(_wait_for(lambda: not sched._scan_lock.locked()))
        last = sched.status()["last_scan"]
        self.assertEqual(last["status"], "skipped")
        self.assertIn("external_processing_not_authorized", last["error"])
        self.assertEqual(provider.calls, [], "未授权的手动巡检也必须零外发")


if __name__ == "__main__":
    unittest.main(verbosity=2)
