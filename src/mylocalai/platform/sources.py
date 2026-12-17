# -*- coding: utf-8 -*-
"""信息发现源（platform/sources.py）：监控词 → 候选列表。

内置 provider（计划决策 2：监控词 + 搜索引擎 + RSS 都要；信息源管理再加巡检源）：
  - `SearchDiscoveryProvider`：包 retrieval.search.search_all（360/百度聚合），
    授权门与检索层同口径（external_allowed("public-search")，每次现取）；
  - `RssDiscoveryProvider`：平台规则 rss_sources 里配置的 RSS/Atom 源，
    抓取复用 retrieval.search._safe_fetch 的逐跳 SSRF 防护（不重复实现安全层），
    按关键词过滤条目。热榜（微博热搜等无公开 API 的源）经 RSSHub 之类中转后
    同样走本 provider，无需新代码——扩展点即"再加一条 rss_sources 配置"；
  - `PatrolSourceProvider`：巡检信息源（store.patrol_sources，用户可配/可停用/
    可绑定监控词）。rss 类源复用上面的 feed 解析路径；page 类源走"页面链接
    粗糖提取"（安全取页 → 抽链接 → 锚文本命中监控词），覆盖门户/专题页这类
    没有 feed 的静态列表页。单源试运行入口 test_source 供平台 /test 端点用。

外发授权（BUG-03/04，fail-closed）：所有真正抓取的路径（RSS feed / page 页 /
单源试运行）在发请求前都调 `_external_gate()` 现取偏好并校验
`external_allowed("public-search")`——未授权零 HTTP；偏好读取/求值异常按未授权
处理，不沿用任何构造期快照。

统一契约（runner 只面对这个形状）：
    discover(query, k, query_id=None) -> ProviderResult{candidates, degraded, error}
  - **绝不抛异常**：单源失败/超时/解析坏 → 该源 degraded + error，不影响其他源；
  - 未授权不是错误而是合法状态：degraded=True + error=external_processing_not_authorized，
    由上层决定跳过巡检并记录原因（隐私 fail-closed，不静默）。
  - query_id 由 runner 按库内监控词 id 透传：只有 PatrolSourceProvider 用它
    （经 store.sources_for_query 取"全局源 ∪ 绑定本词的源"）；搜索/RSS 两个
    内置源与监控词 id 无关，收下即忽略。
"""

from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from mylocalai.platform.candidates import FeedCandidate, url_dedup_key
from mylocalai.retrieval.sources import (classify_domain, extract_date,
                                         normalize_host)

__all__ = ["ProviderResult", "DiscoveryProvider", "SearchDiscoveryProvider",
           "RssDiscoveryProvider", "PatrolSourceProvider", "build_providers"]

#: 搜索提供方名（隐私授权表里的 provider id，与 retrieval/search.py 的默认口径一致）。
SEARCH_PROVIDER_ID = "public-search"

#: RSS 抓取上限（与检索层 _FETCH_* 同量级；RSS 文档小，刻意收紧）。
_RSS_MAX_BYTES = 1_000_000
_RSS_TIMEOUT = 10
_RSS_MAX_ITEMS = 30           # 单源最多取的条目数（过滤前）
_RSS_MIN_TEXT = 20            # 标题+摘要短于此的条目丢弃（导航/空条目）

#: 页面抓取上限（page 类巡检源：HTML 带脚本样式，比 RSS 宽一点仍刻意收紧）。
_PAGE_MAX_BYTES = 600_000
_PAGE_TIMEOUT = 10

# 当前巡查调用线程的绝对截止时刻。采用 thread-local，避免并行测试或其他
# provider 调用互相覆盖预算。只能约束本模块负责的 RSS/page 同步 fetch。
_DISCOVERY_DEADLINE = threading.local()


@contextmanager
def discovery_deadline(deadline_at: Optional[float]):
    """为当前线程内置 RSS/page 请求设置巡查 deadline（monotonic 秒）。"""
    previous = getattr(_DISCOVERY_DEADLINE, "at", None)
    _DISCOVERY_DEADLINE.at = deadline_at
    try:
        yield
    finally:
        _DISCOVERY_DEADLINE.at = previous


def _bounded_timeout(configured: float) -> float:
    """源 timeout 夹到巡查剩余预算；预算已耗尽时不发请求。"""
    deadline_at = getattr(_DISCOVERY_DEADLINE, "at", None)
    if deadline_at is None:
        return float(configured)
    remaining = float(deadline_at) - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("scan_deadline_exhausted")
    return max(0.001, min(float(configured), remaining))


def _external_gate(provider_id: str = SEARCH_PROVIDER_ID) -> Tuple[bool, str]:
    """外发授权门（与检索层同口径 ``public-search``，每次现取、fail-closed）。

    返回 ``(是否允许, 诊断原因)``。长生命周期 provider 不得沿用构造期快照：
    用户撤权/授权必须在下一次抓取前生效（BUG-03/04）；偏好读取或求值异常
    一律按未授权处理，绝不默认放行。
    """
    try:
        from mylocalai.core.privacy import current_preferences
        return bool(current_preferences().external_allowed(provider_id)), ""
    except Exception as exc:  # noqa: BLE001  偏好读取失败按未授权（fail-closed）
        return False, f"privacy_check_failed: {type(exc).__name__}"


@dataclass
class ProviderResult:
    """一次发现的结果：候选列表 + 降级标记 + 原因。"""

    candidates: List[FeedCandidate] = field(default_factory=list)
    degraded: bool = False
    error: str = ""


class DiscoveryProvider:
    """发现源协议：name + discover。实现必须是纯 IO 封装（不碰库、不碰 LLM）。"""

    name = "abstract"

    def discover(self, query: str, k: int,
                 query_id: Optional[int] = None) -> ProviderResult:  # pragma: no cover - 协议
        raise NotImplementedError


def _split_terms(query: str) -> List[str]:
    """监控词 → 检索/过滤词：按空白与逗号切分，保留长度≥2 的词（单词噪音大）。"""
    parts = re.split(r"[\s,，、;；]+", str(query or "").strip())
    return [p for p in parts if len(p) >= 2] or ([str(query or "").strip()]
                                              if str(query or "").strip() else [])


class SearchDiscoveryProvider(DiscoveryProvider):
    """搜索引擎发现源：包 search_all，授权门逐次检查（设置改动即时生效）。"""

    name = "search"

    def __init__(self, provider_id: str = SEARCH_PROVIDER_ID) -> None:
        self._provider_id = provider_id

    def _authorized(self) -> Tuple[bool, str]:
        return _external_gate(self._provider_id)

    def discover(self, query: str, k: int,
                 query_id: Optional[int] = None) -> ProviderResult:
        # query_id：runner 按库内监控词 id 透传；搜索源与词无关，忽略。
        allowed, why = self._authorized()
        if not allowed:
            return ProviderResult(degraded=True,
                                  error="external_processing_not_authorized"
                                  + (f"（{why}）" if why else ""))
        try:
            from mylocalai.retrieval.search import search_all
            out = search_all(query, k=max(1, int(k)))
        except Exception as exc:  # noqa: BLE001  检索层自身承诺不抛，双保险
            return ProviderResult(degraded=True, error=f"search_failed: {type(exc).__name__}")
        if not isinstance(out, dict):
            # 检索适配器/插件协议漂移不能穿透 provider 并被误记成 query 崩溃。
            return ProviderResult(degraded=True, error="search_bad_shape")
        if out.get("blocked"):
            return ProviderResult(degraded=True,
                                  error=str(out.get("error") or "external_processing_not_authorized"))
        engines = out.get("engines") or {}
        results = out.get("results") or []
        # 有结果但全部后端报错 ≠ 成功；部分后端失败只记 degraded（候选照常用）。
        # 2026-11-25 检索层韧性（D）：search_all 带 degraded 口径时直接吃它——
        # "真的 0 条"（status=empty）不算降级；被反爬拦截（all_blocked）、无可用源
        # （no_sources）、全失败（all_failed）才算，并把中文原因带出去。
        if "degraded" in out:
            degraded = bool(out.get("degraded"))
        else:
            degraded = bool(results) is False and bool(engines)
            if engines and all(not e.get("ok") for e in engines.values()
                               if isinstance(e, dict)):
                degraded = True
        error = str(out.get("degraded_reason") or "")
        status = str(out.get("status") or "")
        if status in ("all_blocked", "no_sources", "all_failed", "partial"):
            degraded = True
            if not error:
                error = f"search_{status}"
        from mylocalai.platform.candidates import candidate_from_search_result
        candidates = [c for c in (candidate_from_search_result(r, source=self.name)
                                  for r in results) if c is not None]
        return ProviderResult(candidates=candidates, degraded=degraded, error=error)


class RssDiscoveryProvider(DiscoveryProvider):
    """RSS/Atom 发现源：配置的 feed 列表 + 关键词过滤。

    抓取安全（BUG-03/04/12）：每次抓取先过实时授权门（未授权零 HTTP）；
    再走检索层 _safe_fetch——只允许 http/https、逐跳（含每个重定向目标）校验
    解析后主机为公网地址、不自动跟随重定向、跳数上限 3、流式累计硬字节上限
    立即停止、所有路径关闭响应。XML 解析前剥掉 DOCTYPE/ENTITY（stdlib ET
    不解析外部实体，剥掉是纵深防御）。
    """

    name = "rss"

    def __init__(self, feeds: Optional[List[Dict[str, Any]]] = None) -> None:
        self._feeds = [f for f in (feeds or []) if f.get("enabled", True)
                       and str(f.get("url") or "").startswith(("http://", "https://"))]

    def discover(self, query: str, k: int,
                 query_id: Optional[int] = None) -> ProviderResult:
        # query_id：runner 按库内监控词 id 透传；RSS 源来自规则配置，与词无关，忽略。
        if not self._feeds:
            return ProviderResult(degraded=True, error="no_rss_sources_configured")
        terms = _split_terms(query)
        if not terms:
            return ProviderResult(degraded=True, error="empty_query")
        candidates: List[FeedCandidate] = []
        errors: List[str] = []
        for feed in self._feeds:
            if len(candidates) >= max(1, int(k)):
                break
            items, err = self._fetch_feed(str(feed.get("url") or ""))
            if err:
                errors.append(f"{feed.get('name') or feed.get('url')}: {err}")
                continue
            for item in items:
                if len(candidates) >= max(1, int(k)):
                    break
                text = f"{item.title} {item.snippet}".lower()
                if not any(t.lower() in text for t in terms):
                    continue
                candidates.append(item)
        if errors and not candidates:
            return ProviderResult(degraded=True, error="；".join(errors)[:300])
        return ProviderResult(candidates=candidates, degraded=bool(errors),
                              error="；".join(errors)[:300] if errors else "")

    # ---- 内部：抓取与解析 ----

    def _fetch_feed(self, url: str) -> Tuple[List[FeedCandidate], str]:
        """抓一个 feed → (候选, 错误串)。任何失败都返回 ([], reason)，不抛。

        顺序：授权门（每次现取，未授权零外发）→ 逐跳安全抓取（scheme/公网主机
        逐跳校验、不自动跟随重定向、跳数上限 3、流式累计硬字节上限、所有路径
        关闭响应）→ XML 解析。抓取安全层在 retrieval.search._safe_fetch。
        """
        allowed, why = _external_gate()
        if not allowed:
            return [], "external_processing_not_authorized" + (
                f"（{why}）" if why else "")
        try:
            from mylocalai.retrieval.search import _safe_fetch
            outcome = _safe_fetch(
                url, timeout=_bounded_timeout(_RSS_TIMEOUT), max_bytes=_RSS_MAX_BYTES,
                headers={"User-Agent": "Mozilla/5.0 (compatible; MyLocalAI-Platform/1.0)",
                         "Accept": "application/rss+xml,application/xml,text/xml,*/*"})
            if not outcome.ok:
                return [], outcome.error or "fetch_failed"
            raw = outcome.body or b""
            text = _decode_xml(raw)
            return self._parse_feed(text, outcome.url or url)
        except TimeoutError:
            return [], "scan_deadline_exhausted"
        except Exception as exc:  # noqa: BLE001  单源失败不拖垮整个发现
            return [], f"{type(exc).__name__}"

    def _parse_feed(self, xml_text: str, feed_url: str) -> Tuple[List[FeedCandidate], str]:
        """解析 RSS 2.0 / Atom → (候选, 错误串)。

        坏 XML → ([], "xml_parse_error")：**解析失败必须与"空 feed"区分**——
        前者是源坏了（degraded），后者是合法空结果。
        安全：解析前剥掉 DOCTYPE/ENTITY 声明（stdlib ET 本就不解析外部实体，
        剥掉是纵深防御；未定义的实体引用会让解析失败——fail-closed，不泄内容）。
        """
        if "<!DOCTYPE" in xml_text or "<!ENTITY" in xml_text:
            xml_text = re.sub(r"<!DOCTYPE[^>]*>", "", xml_text, flags=re.I)
            xml_text = re.sub(r"<!ENTITY[^>]*>", "", xml_text, flags=re.I)
        try:
            root = ET.fromstring(xml_text)
        except ET.ParseError:
            return [], "xml_parse_error"
        tag = _localname(root.tag)
        items: List[ET.Element] = []
        if tag == "rss":
            channel = root.find("channel")
            items = channel.findall("item") if channel is not None else []
        elif tag in ("feed", "rdf:RDF", "RDF"):
            items = (root.findall("{http://www.w3.org/2005/Atom}entry")
                     or root.findall("entry") or root.findall("item"))
        feed_name = _text_of(root.find("channel/title")) or _localname(root.tag)
        out: List[FeedCandidate] = []
        for item in items[:_RSS_MAX_ITEMS]:
            cand = self._item_to_candidate(item, feed_url, feed_name)
            if cand is not None:
                out.append(cand)
        return out, ""

    def _item_to_candidate(self, item: ET.Element, feed_url: str,
                           feed_name: str) -> Optional[FeedCandidate]:
        title = _text_of(_first(item, ("title",)))
        link = _link_of(item)
        summary = _text_of(_first(item, ("description", "summary", "content"))) \
            or _text_of(_first(item, ("abstract",)))
        if not title or not link or len(f"{title}{summary}") < _RSS_MIN_TEXT:
            return None
        published = _text_of(_first(item, ("pubDate", "published", "updated", "date"))) or ""
        return FeedCandidate(
            title=title[:200], url=link, snippet=re.sub(r"<[^>]+>", "", summary)[:2000],
            domain=normalize_host(link), domain_tier=classify_domain(link),
            published_at=published[:40], source=f"rss:{feed_name}"[:60])


class PatrolSourceProvider(DiscoveryProvider):
    """巡检信息源（store.patrol_sources）：用户可配、可停用、可绑定监控词。

    源清单经 `store.sources_for_query(query_id)` 取（全局无绑定源 ∪ 绑定本词的
    源，仅启用；query_id=None 时只见全局源），按 kind 分发：
      - rss ：复用 RssDiscoveryProvider 的抓取/解析路径（_fetch_feed），
               再按 _split_terms 过滤（与内置 rss discover 同逻辑）；
      - page：页面链接粗糖提取（_fetch_page_candidates）——不抓正文、不渲染 JS，
               只把页面里指向可靠档位域名且锚文本命中监控词的链接当候选。

    契约同其他 provider：绝不抛异常；单源失败/无匹配 → error 带源名，
    全失败 degraded，部分失败 degraded=True 但候选照常用。
    """

    name = "patrol"

    def __init__(self, store: Any, page_max_links: int = 20) -> None:
        self._store = store
        self._page_max_links = max(1, int(page_max_links))
        # 只借用抓取/解析实现（源不走它的配置，走 store 清单）
        self._rss = RssDiscoveryProvider([])

    def discover(self, query: str, k: int,
                 query_id: Optional[int] = None) -> ProviderResult:
        try:
            srcs = [s for s in (self._store.sources_for_query(query_id) or [])
                    if isinstance(s, dict)]
        except Exception as exc:  # noqa: BLE001  库层故障 → 该源整体降级不抛
            return ProviderResult(degraded=True,
                                  error=f"patrol_sources_unavailable: {type(exc).__name__}")
        if not srcs:
            return ProviderResult(degraded=True, error="no_patrol_sources_configured")
        terms = _split_terms(query)
        if not terms:
            return ProviderResult(degraded=True, error="empty_query")
        cap = max(1, int(k))
        candidates: List[FeedCandidate] = []
        errors: List[str] = []
        seen: set = set()                      # 跨源去重（同链接多源只留第一条）
        for src in srcs:
            if len(candidates) >= cap:
                break
            url = str(src.get("url") or "").strip()
            name = str(src.get("name") or url or "未命名源")
            if not url.startswith(("http://", "https://")):
                errors.append(f"{name}: url_invalid")
                continue
            kind = str(src.get("kind") or "").strip().lower()
            if kind == "rss":
                items, err = self._rss._fetch_feed(url)
                if err:
                    errors.append(f"{name}: {err}")
                    continue
                for item in items:
                    if len(candidates) >= cap:
                        break
                    text = f"{item.title} {item.snippet}".lower()
                    if not any(t.lower() in text for t in terms):
                        continue
                    key = url_dedup_key(item.url)
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    candidates.append(item)
            elif kind == "page":
                items, err = self._fetch_page_candidates(url, name, query,
                                                         cap - len(candidates))
                if err:
                    errors.append(f"{name}: {err}")
                    continue
                for item in items:
                    key = url_dedup_key(item.url)
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    candidates.append(item)
            else:
                errors.append(f"{name}: kind_unsupported")
        if errors and not candidates:
            return ProviderResult(degraded=True, error="；".join(errors)[:300])
        return ProviderResult(candidates=candidates, degraded=bool(errors),
                              error="；".join(errors)[:300] if errors else "")

    def test_source(self, source: Dict[str, Any], query: str,
                    k: int = 5) -> ProviderResult:
        """单源试运行（平台 /test 端点用）：对单个源 dict 跑一次 discover 逻辑。

        不走 store 清单——源字典由调用方（API 层）直接给出，保存前也能先试跑。
        失败/零匹配如实 degraded，绝不抛。
        """
        src = source if isinstance(source, dict) else {}
        name = str(src.get("name") or src.get("url") or "未命名源")
        url = str(src.get("url") or "").strip()
        kind = str(src.get("kind") or "").strip().lower()
        # 试运行也是外发：发请求前先过实时授权门（含 /test 与 alias 两条路由
        # 共用的本次实现；未授权零外发，如实 degraded 而不是静默成功）。
        allowed, why = _external_gate()
        if not allowed:
            return ProviderResult(degraded=True,
                                  error=f"{name}: external_processing_not_authorized"
                                        + (f"（{why}）" if why else ""))
        if not url.startswith(("http://", "https://")):
            return ProviderResult(degraded=True, error=f"{name}: url_invalid")
        terms = _split_terms(query)
        if not terms:
            return ProviderResult(degraded=True, error="empty_query")
        try:
            if kind == "rss":
                items, err = self._rss._fetch_feed(url)
                if err:
                    return ProviderResult(degraded=True, error=f"{name}: {err}")
                cands = [it for it in items
                         if any(t.lower() in f"{it.title} {it.snippet}".lower()
                                for t in terms)]
                return ProviderResult(candidates=cands[:max(1, int(k))])
            if kind == "page":
                items, err = self._fetch_page_candidates(url, name, query, k)
                if err:
                    return ProviderResult(degraded=True, error=f"{name}: {err}")
                return ProviderResult(candidates=items[:max(1, int(k))])
            return ProviderResult(degraded=True, error=f"{name}: kind_unsupported")
        except Exception as exc:  # noqa: BLE001  试运行绝不抛
            return ProviderResult(degraded=True,
                                  error=f"{name}: {type(exc).__name__}")

    # ---- 内部：page 类源的页面链接粗糖提取 ----

    def _fetch_page_candidates(self, url: str, name: str, query: str,
                               k: int) -> Tuple[List[FeedCandidate], str]:
        """安全取一个页面 → 抽链接 → 锚文本命中监控词 → (候选, 错误串)。

        口径：授权门（每次现取，未授权零外发）→ 逐跳安全抓取（scheme/公网主机
        逐跳校验、不自动跟随重定向、跳数上限 3、流式累计硬字节上限、所有路径
        关闭响应）→ 复用 browser.extract_links（只收可靠档位域名的链接、相对
        地址按 base_url 绝对化、锚文本去标签），再要求锚文本命中 _split_terms
        任一 词（大小写不敏感）。任何失败返回 ([], reason)，不抛。
        """
        allowed, why = _external_gate()
        if not allowed:
            return [], "external_processing_not_authorized" + (
                f"（{why}）" if why else "")
        try:
            from mylocalai.retrieval.search import _decode_html, _safe_fetch
            outcome = _safe_fetch(
                url, timeout=_bounded_timeout(_PAGE_TIMEOUT), max_bytes=_PAGE_MAX_BYTES,
                headers={"User-Agent": "Mozilla/5.0 (compatible; MyLocalAI-Platform/1.0)",
                         "Accept": "text/html,application/xhtml+xml,*/*"})
            if not outcome.ok:
                return [], outcome.error or "fetch_failed"
            raw = outcome.body or b""
            if not raw:
                return [], "empty_page"
            html = _decode_html(raw)
            from mylocalai.retrieval.browser import extract_links
            links = extract_links(html, outcome.url or url, self._page_max_links)
            if not links:
                return [], "no_links_extracted"
            terms = _split_terms(query)
            if not terms:
                return [], "empty_query"
            out: List[FeedCandidate] = []
            seen: set = set()
            for link in links:
                if len(out) >= max(1, int(k)):
                    break
                anchor = str(link.get("title") or "").strip()
                href = str(link.get("url") or "").strip()
                if not anchor or not href.startswith(("http://", "https://")):
                    continue
                if not any(t.lower() in anchor.lower() for t in terms):
                    continue
                key = url_dedup_key(href)
                if not key or key in seen:
                    continue
                seen.add(key)
                out.append(FeedCandidate(
                    title=anchor[:200], url=href, snippet="",
                    domain=normalize_host(href), domain_tier=classify_domain(href),
                    published_at=extract_date(anchor, href) or "",
                    source=f"page:{name}"[:60]))
            if not out:
                return [], "no_matching_links"
            return out, ""
        except TimeoutError:
            return [], "scan_deadline_exhausted"
        except Exception as exc:  # noqa: BLE001  单源失败不拖垮整个发现
            return [], f"{type(exc).__name__}"


def build_providers(rules: Dict[str, Any],
                    store: Any = None) -> Tuple[List[DiscoveryProvider], List[str]]:
    """按平台规则装配发现源：搜索引擎常驻；RSS 源按 rss_sources 配置装配；
    store 在场时末尾追加 PatrolSourceProvider（巡检信息源，用户可配）。

    返回 (providers, warnings)。规则段缺失/写坏 → 只装配已有源并留告警
    （坏配置不挡住已有能力，与全项目"段级降级"一致）；store=None 时行为
    与本函数加 store 参数之前完全一致。
    """
    warnings: List[str] = []
    providers: List[DiscoveryProvider] = [SearchDiscoveryProvider()]
    raw = (rules or {}).get("rss_sources")
    if raw is not None:
        if not isinstance(raw, list):
            warnings.append("rss_sources 段不是数组，已忽略（仅使用搜索引擎源）")
        else:
            feeds = [f for f in raw if isinstance(f, dict) and f.get("enabled", True)]
            if feeds:
                providers.append(RssDiscoveryProvider(feeds))
    if store is not None:
        providers.append(PatrolSourceProvider(store))
    return providers, warnings


# ---- XML 小工具（命名空间无关） ----


def _localname(tag: Any) -> str:
    return str(tag or "").rsplit("}", 1)[-1]


def _text_of(el: Optional[ET.Element]) -> str:
    if el is None or el.text is None:
        return ""
    return re.sub(r"\s+", " ", el.text).strip()


def _first(item: ET.Element, names: Tuple[str, ...]) -> Optional[ET.Element]:
    for child in item:
        if _localname(child.tag) in names:
            return child
    return None


def _link_of(item: ET.Element) -> str:
    """RSS 的 <link>text</link> 与 Atom 的 <link href="..."/> 都认。"""
    for child in item:
        if _localname(child.tag) != "link":
            continue
        href = child.get("href")
        if href:
            return href.strip()
        if child.text and child.text.strip():
            return child.text.strip()
    return ""


def _decode_xml(raw: bytes) -> str:
    """按 XML 声明 → utf-8 → gbk 顺序解码（中文 RSS 常见 gb2312）。"""
    m = re.search(rb'encoding=["\']([\w-]+)', raw[:2048])
    for enc in ([m[1].decode("ascii", "ignore")] if m else []) + ["utf-8", "gbk", "gb18030"]:
        try:
            return raw[:_RSS_MAX_BYTES].decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw[:_RSS_MAX_BYTES].decode("utf-8", "replace")
