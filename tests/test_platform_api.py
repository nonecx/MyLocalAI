# -*- coding: utf-8 -*-
"""平台 API 与前端自洽测试（P6 + 方案 G 改版 + v7 信息源/领域 + v12 巡检报告）：
   端点契约（状态/信息流/预警/监控词 CRUD/巡检触发/巡检记录/信息源 CRUD 与试运行/领域表/监控词领域手设/巡检报告列表与详情）+
   前后端自洽（platform.js 的每个接口路径、元素 id、platform-* class 都有落点；
   cards.js 的 renderPlatform 用的 platform-* 类在 platform.css 有定义）。

方案 G（热榜/新闻信息流）改版后，前端自洽断言在「动态提取」之外另加**点名契约**：
index.html 平台视图的 41 个核心元素 id、通栏 Tab（main-tabs / mainTabs）、
筛选 chips（platformFilterRow 的 data-risk）、管理抽屉（platformDrawer 家族：
信息源 / 监控词[含领域下拉与编辑态] / 巡检记录 / 授权引导）、
巡检报告卡（platformReport 家族），
并断言旧版「面板栈 + 预警横幅」遗留标记一处不留。改 UI 骨架必须同步改这里。

数据用 PlatformStore 临时库，经 platform_api.set_store/set_scheduler 注入
（与 app.get_dossier_service 同一工厂注入模式）；引擎不参与。

运行（项目根目录下）：
    .venv/Scripts/python.exe -X utf8 -m unittest tests.test_platform_api -v
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src" / "mylocalai" / "web"))   # 让 `import app` 能找到 web/app.py

STATIC = ROOT / "src" / "mylocalai" / "web" / "static"

#: 方案 G 新契约：index.html 监测平台视图点名的核心元素 id（共 48 个）。
#: 结构 = 通栏 Tab（对话｜监测平台）+ 状态摘要条 + 筛选 chips + 热榜信息流
#: + 巡检报告卡（platformReport 家族）+ 空态双引导 + 右侧管理抽屉（信息源 /
#: 监控词[领域下拉+编辑态] / 巡检记录 / 授权引导）。
#: 与 README「监测平台」章节、docs/监测平台规格-2026-11-20.md §7 同口径；
#: 改 UI 骨架必须同步改这里。
PLATFORM_CORE_IDS = (
    # 通栏视图切换 Tab
    "navChat", "navPlatform", "mainTabs",
    # 平台视图容器 + 状态摘要条
    "platformView", "platformStatusBar", "platformStatusDot", "platformSummary",
    # 摘要条动作 + 巡检提示行
    "platformScanBtn", "platformScanTopic", "platformManageBtn", "platformScanHint",
    # 巡查进度条（后端 /status.progress 驱动；阶段/百分比/详情/已用时）
    "platformScanProgress", "platformScanProgressLabel", "platformScanProgressPercent",
    "platformScanProgressElapsed", "platformScanProgressBar", "platformScanProgressDetail",
    # 筛选 chips 行 + 信息流
    "platformFilterRow", "platformFeed",
    # 巡检报告卡（v12：platform.js renderReport 按 id 填充；GET /reports）
    "platformReport", "platformReportTitle", "platformReportSummary",
    "platformReportTopics", "platformReportAnalysis", "platformReportRisks",
    "platformReportFollowups", "platformReportMeta",
    # 空态双引导
    "platformEmpty", "platformEmptyBtn",
    # 管理抽屉（遮罩 / 面板 / 关闭）
    "platformDrawer", "platformDrawerMask", "platformDrawerClose",
    # 抽屉：信息源管理（v7：rss/page 源，全局/按词绑定，单源试运行）
    "platformSourceName", "platformSourceUrl", "platformSourceKind",
    "platformSourceBindings", "platformSourceAddBtn", "platformSourceList",
    "platformSourceHint",
    # 抽屉：监控词管理（v7 加领域下拉 + 编辑态保存/取消）
    "platformWatchInput", "platformWatchAddBtn", "platformWatchList",
    "platformWatchDomain", "platformWatchSaveBtn", "platformWatchCancelEditBtn",
    # 抽屉：巡检记录时间线
    "platformScans",
    # 抽屉：未授权引导卡（fail-closed）
    "platformDrawerAuth", "platformAuthSettingsBtn",
)

#: 方案 G 之前的旧版遗留标记（面板栈 + 预警横幅）：新契约里一处都不该留。
PLATFORM_LEGACY_MARKERS = ("site-nav", "platformWarningBanner", "platform-warning")

#: 信息流筛选 chips 的 data-risk 取值（"" = 全部；high,urgent = 预警档）。
PLATFORM_FILTER_RISKS = ("", "high,urgent", "suspect", "notice")


def _read_static(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


class StubScheduler:
    """status/trigger 全桩（不真跑巡检）。"""

    def __init__(self, status=None, started=True):
        self._status = status or {
            "enabled": False, "interval_s": 900, "running": False,
            "scan_in_progress": False, "last_scan": {}, "last_error": "",
            "progress": None, "rule_warnings": [],
        }
        self._started = started
        self.triggers = 0
        self.query_ids = []
        self.unlimited_seen = []

    def status(self):
        return dict(self._status)

    def trigger_async(self, queries=None, query_ids=None,
                      unlimited_deep_verify=False):
        self.triggers += 1
        self.query_ids.append(list(query_ids) if query_ids is not None else None)
        self.unlimited_seen.append(bool(unlimited_deep_verify))
        return self._started


class PlatformApiTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from mylocalai.web import platform_api
        except Exception as exc:  # noqa: BLE001  fastapi 缺失时整组跳过
            raise unittest.SkipTest(f"无法导入 platform_api: {type(exc).__name__}: {exc}")
        cls.platform_api = platform_api
        # 主线已把 platform_router 挂进 web/app.py（2026-11-24 修「触发失败：
        # HTTP 404」——漏挂时平台视图每个请求都是 404）。这里仍自建最小 app 挂
        # 被测 router：端点契约用注入的临时 store 与桩调度器跑，与真 app 的
        # 进程级惰性单例隔离；应用级「真挂上了」断言见 TestPlatformAppMounting。
        standalone = FastAPI()
        standalone.include_router(platform_api.router)
        cls.client = TestClient(standalone)

    def setUp(self) -> None:
        from mylocalai.platform.store import PlatformStore
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = PlatformStore(Path(self.tmp.name) / "dossier.db")
        self.addCleanup(self.store.close)
        self.scheduler = StubScheduler()
        # 直接换模块级单例（set_store/set_scheduler；退出时置空恢复惰性创建）
        self.platform_api.set_store(self.store)
        self.platform_api.set_scheduler(self.scheduler)
        self.addCleanup(self.platform_api.set_store, None)
        self.addCleanup(self.platform_api.set_scheduler, None)


class TestPlatformEndpoints(PlatformApiTestBase):
    def test_status_shape(self):
        resp = self.client.get("/api/platform/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        for key in ("enabled", "interval_s", "running", "scan_in_progress",
                    "progress", "last_scan", "external_authorized"):
            self.assertIn(key, data)
        self.assertIsNone(data["progress"])

    def test_status_progress_passthrough(self):
        """进行中：/status 原样透传 progress 快照（含后端实时 elapsed_s）；结束后为 None。"""
        progress = {"stage": "reporting", "label": "正在生成巡查报告",
                    "detail": "模型正在整理本轮叙述、发现与六类分析（最长约 10 分钟）…",
                    "percent": 90.0, "elapsed_s": 12.5}
        self.scheduler._status.update({"scan_in_progress": True, "progress": progress})
        data = self.client.get("/api/platform/status").json()
        self.assertEqual(data["progress"], progress)
        self.scheduler._status.update({"scan_in_progress": False, "progress": None})
        self.assertIsNone(self.client.get("/api/platform/status").json()["progress"])

    def test_feed_empty_and_filtered(self):
        resp = self.client.get("/api/platform/feed?limit=10")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["entries"], [])
        self.assertEqual(resp.json()["topics"], [])
        qid = self.store.add_watch_query("话题")
        eid = self.store.add_feed_entry(query_id=qid, title="t",
                                        url="https://a.example.com/1",
                                        e_score=44.0, status="verified")
        self.store.update_feed_entry(eid, risk_level="high")
        feed = self.client.get("/api/platform/feed").json()["entries"]
        self.assertEqual(len(feed), 1)
        self.assertEqual(feed[0]["status"], "verified")
        self.assertIn("deep_status", feed[0])
        self.assertIn("deep_reason", feed[0])
        # 端点增加深查契约字段，但不会改写既有 status 含义。
        self.store.update_feed_entry(eid, deep_status="degraded",
                                     deep_reason="analysis_degraded")
        enriched = self.client.get("/api/platform/feed").json()["entries"][0]
        self.assertEqual(enriched["status"], "verified")
        self.assertEqual(enriched["deep_status"], "degraded")
        self.assertEqual(enriched["deep_reason"], "analysis_degraded")
        warnings = self.client.get("/api/platform/warnings").json()["entries"]
        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0]["risk_level"], "high")
        self.assertEqual(self.client.get(
            "/api/platform/feed?risk=notice").json()["entries"], [])

    def test_feed_exposes_topic_labels_and_groups_entries(self):
        """多话题信息流为每条候选补监控词，并按 query_id 分组。"""
        qid_a = self.store.add_watch_query("话题甲")
        qid_b = self.store.add_watch_query("话题乙")
        self.store.add_feed_entry(query_id=qid_a, title="甲的候选",
                                  url="https://a.example.com/1")
        self.store.add_feed_entry(query_id=qid_b, title="乙的候选",
                                  url="https://b.example.com/1")

        data = self.client.get("/api/platform/feed").json()
        entries = {entry["title"]: entry for entry in data["entries"]}
        self.assertEqual(entries["甲的候选"]["query_id"], qid_a)
        self.assertEqual(entries["甲的候选"]["query_text"], "话题甲")
        self.assertEqual(entries["乙的候选"]["query_id"], qid_b)
        self.assertEqual(entries["乙的候选"]["query_text"], "话题乙")

        topics = {topic["query_id"]: topic for topic in data["topics"]}
        self.assertEqual(topics[qid_a]["query"], "话题甲")
        self.assertEqual([entry["title"] for entry in topics[qid_a]["entries"]],
                         ["甲的候选"])
        self.assertEqual(topics[qid_b]["query"], "话题乙")
        self.assertEqual([entry["title"] for entry in topics[qid_b]["entries"]],
                         ["乙的候选"])

    def test_watch_crud(self):
        created = self.client.post("/api/platform/watch",
                                   json={"query": "自来水 投毒"})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["query"], "自来水 投毒")
        dup = self.client.post("/api/platform/watch", json={"query": "自来水 投毒"})
        self.assertEqual(dup.status_code, 409)
        empty = self.client.post("/api/platform/watch", json={"query": "  "})
        self.assertEqual(empty.status_code, 400)
        too_long = self.client.post("/api/platform/watch",
                                    json={"query": "x" * 201})
        self.assertEqual(too_long.status_code, 400)
        listed = self.client.get("/api/platform/watch").json()["queries"]
        self.assertEqual(len(listed), 1)
        qid = listed[0]["id"]
        deleted = self.client.delete(f"/api/platform/watch/{qid}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.client.get("/api/platform/watch").json()["queries"], [])
        missing = self.client.delete("/api/platform/watch/999")
        self.assertEqual(missing.status_code, 404)
        bad_id = self.client.delete("/api/platform/watch/0")
        self.assertEqual(bad_id.status_code, 400)

    def test_scan_trigger(self):
        resp = self.client.post("/api/platform/scan")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["started"])
        self.assertEqual(self.scheduler.triggers, 1)

    def test_scan_trigger_busy(self):
        self.scheduler._started = False
        resp = self.client.post("/api/platform/scan")
        self.assertFalse(resp.json()["started"])     # 单飞：不叠加，如实告知

    def test_scan_trigger_selected_topic_id(self):
        query_id = self.store.add_watch_query("指定话题")
        response = self.client.post("/api/platform/scan",
                                    json={"query_id": query_id})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["started"])
        self.assertEqual(self.scheduler.query_ids[-1], [query_id])

    def test_scan_trigger_selected_disabled_or_missing_topic_rejected(self):
        disabled_id = self.store.add_watch_query("已停用话题")
        self.assertTrue(self.store.set_watch_query_enabled(disabled_id, False))
        disabled = self.client.post("/api/platform/scan",
                                    json={"query_id": disabled_id})
        self.assertEqual(disabled.status_code, 409)
        missing = self.client.post("/api/platform/scan",
                                   json={"query_id": 999999})
        self.assertEqual(missing.status_code, 400)
        self.assertEqual(self.scheduler.triggers, 0)

    def test_scan_trigger_rejects_unknown_scope_key(self):
        response = self.client.post("/api/platform/scan",
                                    json={"topic_id": 123})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.scheduler.triggers, 0)

    def test_scans_list_and_detail(self):
        sid = self.store.start_scan_run()
        self.assertTrue(self.store.finish_scan_run(sid, "completed", queries=1,
                                                   candidates=2, verified=1))
        listed = self.client.get("/api/platform/scans").json()["scans"]
        self.assertEqual(len(listed), 1)
        detail = self.client.get(f"/api/platform/scans/{sid}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["scan"]["status"], "completed")
        missing = self.client.get("/api/platform/scans/999")
        self.assertEqual(missing.status_code, 404)

    def test_reports_list_empty_and_populated(self):
        """空库是合法输出（reports=[]）；有数据时按 id 倒序、形状含 payload。"""
        empty = self.client.get("/api/platform/reports")
        self.assertEqual(empty.status_code, 200)
        self.assertEqual(empty.json()["reports"], [])
        self.assertIn("external_authorized", empty.json())
        sid = self.store.start_scan_run()
        self.store.save_report(sid, title="第 1 轮巡检报告", llm_status="ok",
                               status="completed",
                               payload={"summary": "代码汇总+LLM 整理",
                                        "counts": {"queries": 1, "candidates": 2,
                                                   "verified": 1}})
        sid2 = self.store.start_scan_run()
        self.store.save_report(sid2, title="第 2 轮巡检报告",
                               llm_status="unavailable", status="completed",
                               payload={"summary": "本轮未生成叙述性报告"})
        listed = self.client.get("/api/platform/reports?limit=1").json()["reports"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["scan_id"], sid2)         # 倒序：最近在前
        self.assertEqual(listed[0]["title"], "第 2 轮巡检报告")
        self.assertEqual(listed[0]["llm_status"], "unavailable")
        self.assertEqual(listed[0]["payload"]["summary"], "本轮未生成叙述性报告")

    def test_reports_limit_clamped(self):
        """limit 夹取 1-50：0 → 1；999 → 50（不信任调用方传来的任意大数）。"""
        for i in range(51):
            sid = self.store.start_scan_run()
            self.store.save_report(sid, title=f"第 {i} 轮", llm_status="ok",
                                   status="completed", payload={})
        clamped_low = self.client.get("/api/platform/reports?limit=0").json()["reports"]
        self.assertEqual(len(clamped_low), 1)
        clamped_high = self.client.get("/api/platform/reports?limit=999").json()["reports"]
        self.assertEqual(len(clamped_high), 50)

    def test_report_detail_200_and_404(self):
        sid = self.store.start_scan_run()
        self.store.save_report(sid, title="第 1 轮巡检报告", llm_status="ok",
                               status="completed", payload={"gaps": []})
        detail = self.client.get(f"/api/platform/reports/{sid}")
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["report"]["title"], "第 1 轮巡检报告")
        self.assertIn("external_authorized", detail.json())
        missing = self.client.get("/api/platform/reports/999")
        self.assertEqual(missing.status_code, 404)
        self.assertIn("巡检报告不存在", missing.json()["detail"])

    def test_status_report_passthrough(self):
        """/status 的 last_scan.report 透传（调度器摘要 → 前端报告卡）。"""
        self.scheduler._status["last_scan"] = {
            "scan_id": 3, "status": "completed",
            "counters": {"queries": 1, "candidates": 2, "verified": 1,
                         "deduped": 0, "degraded": 0},
            "error": "", "warnings": [], "queries": [],
            "report": {"title": "第 3 轮巡检报告", "llm_status": "ok"},
        }
        data = self.client.get("/api/platform/status").json()
        self.assertEqual(data["last_scan"]["report"],
                         {"title": "第 3 轮巡检报告", "llm_status": "ok"})

    def test_start_scheduler_disabled_no_side_effect(self):
        """enabled=false 时启动钩子不构造调度器（import 期零副作用）。"""
        with mock.patch("mylocalai.platform.rules.load_rules",
                        return_value=({"enabled": False}, [])):
            self.assertFalse(self.platform_api.start_scheduler_if_enabled())


class _FakeCandidate:
    """试运行桩候选（端点只透出前三条标题，故只需 title）。"""

    def __init__(self, title: str) -> None:
        self.title = title


class _FakeResult:
    """PatrolSourceProvider.test_source 的桩返回（与 ProviderResult 同形状）。"""

    def __init__(self, candidates, degraded: bool = False, error: str = "") -> None:
        self.candidates = list(candidates)
        self.degraded = degraded
        self.error = error


class TestPlatformSourcesAndDomains(PlatformApiTestBase):
    """v7 新端点契约：领域表 / 信息源 CRUD / 单源试运行 / 监控词领域手设 /
    信息流领域列自洽。数据层行为（级联/去重/外键）由 test_platform_store 覆盖，
    这里只锁 HTTP 契约与对外形状；试运行全程打桩，不联网。

    试运行=外发（BUG-03）：端点先过实时授权门，因此本组用临时偏好文件显式
    授权 public-search（不依赖本机 data/privacy_preferences.json）。
    """

    def setUp(self):
        super().setUp()
        self._prefs_tmp = TemporaryDirectory()
        self.addCleanup(self._prefs_tmp.cleanup)
        prefs_path = Path(self._prefs_tmp.name) / "privacy.json"
        prefs_path.write_text(json.dumps({
            "schema_version": 1,
            "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
            "save_enabled": {"results": False, "raw_input": False,
                             "external_cache": False},
            "external_processing_enabled": True,
            "external_processing_providers": ["public-search"],
        }), encoding="utf-8")
        patcher = mock.patch.dict(
            "os.environ",
            {"MYLOCALAI_PRIVACY_PREFERENCES_PATH": str(prefs_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_domains_endpoint(self):
        from mylocalai.platform import domains as domain_mod
        resp = self.client.get("/api/platform/domains")
        self.assertEqual(resp.status_code, 200)
        items = resp.json()["domains"]
        self.assertEqual(len(items), 12, "领域表应是 12 项")
        self.assertEqual([d["id"] for d in items], domain_mod.domain_ids())
        for item in items:
            for key in ("id", "name", "examples"):
                self.assertIn(key, item)
            self.assertTrue(item["name"])
            self.assertIsInstance(item["examples"], list)

    def test_source_crud_contract(self):
        created = self.client.post("/api/platform/sources",
                                   json={"name": "新华网",
                                         "url": "https://www.xinhuanet.com/rss"})
        self.assertEqual(created.status_code, 201)
        sid = created.json()["id"]
        listed = self.client.get("/api/platform/sources").json()["sources"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], sid)
        self.assertEqual(listed[0]["kind"], "rss")
        self.assertTrue(listed[0]["enabled"])
        self.assertEqual(listed[0]["query_ids"], [])
        # url 重复 → 409（store 去重闸，不是 500）
        dup = self.client.post("/api/platform/sources",
                               json={"name": "同名不同名",
                                     "url": "https://www.xinhuanet.com/rss"})
        self.assertEqual(dup.status_code, 409)
        # 空 name / 空 url → 400
        blank_name = self.client.post("/api/platform/sources",
                                      json={"name": "  ",
                                            "url": "https://a.example.com/rss"})
        self.assertEqual(blank_name.status_code, 400)
        blank_url = self.client.post("/api/platform/sources",
                                     json={"name": "无名源", "url": ""})
        self.assertEqual(blank_url.status_code, 400)
        # kind 非法 → 400（只收 rss/page）
        bad_kind = self.client.post("/api/platform/sources",
                                    json={"name": "坏类型",
                                          "url": "https://b.example.com/rss",
                                          "kind": "atom"})
        self.assertEqual(bad_kind.status_code, 400)
        # page 类型合法
        page = self.client.post("/api/platform/sources",
                                json={"name": "专题页",
                                      "url": "https://c.example.com/topic",
                                      "kind": "page", "note": "门户列表页"})
        self.assertEqual(page.status_code, 201)
        self.assertEqual(self.store.get_patrol_source(page.json()["id"])["kind"], "page")
        # PUT：启停 + 备注 + 绑定一起改
        qid = self.store.add_watch_query("自来水 投毒")
        updated = self.client.put(f"/api/platform/sources/{sid}",
                                  json={"enabled": False, "note": "官方通报",
                                        "query_ids": [qid]})
        self.assertEqual(updated.status_code, 200)
        self.assertTrue(updated.json()["updated"])
        row = self.store.get_patrol_source(sid)
        self.assertFalse(row["enabled"])
        self.assertEqual(row["note"], "官方通报")
        self.assertEqual(row["query_ids"], [qid])
        # 绑定不存在的监控词 → 400（外键冲突，不伪装成去重）
        bad_binding = self.client.put(f"/api/platform/sources/{sid}",
                                      json={"query_ids": [999]})
        self.assertEqual(bad_binding.status_code, 400)
        # 空列表 = 清空全部绑定
        cleared = self.client.put(f"/api/platform/sources/{sid}",
                                  json={"query_ids": []})
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(self.store.get_patrol_source(sid)["query_ids"], [])
        # 404：PUT / DELETE 都不存在
        self.assertEqual(self.client.put("/api/platform/sources/999",
                                         json={"enabled": True}).status_code, 404)
        self.assertEqual(self.client.delete("/api/platform/sources/999").status_code,
                         404)
        # DELETE 真删
        self.assertEqual(self.client.delete(f"/api/platform/sources/{sid}").status_code,
                         200)
        remaining = self.client.get("/api/platform/sources").json()["sources"]
        self.assertEqual([r["id"] for r in remaining], [page.json()["id"]])

    def test_source_add_with_bad_binding_is_400(self):
        """新增时绑定不存在的监控词：外键冲突原样抛 → 400，源也不落库。"""
        resp = self.client.post("/api/platform/sources",
                                json={"name": "S", "url": "https://s.example.com/rss",
                                      "query_ids": [999]})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.client.get("/api/platform/sources").json()["sources"], [])

    def test_source_test_endpoint_bad_url_is_degraded(self):
        """非 http(s) URL：provider 报 url_invalid（不发请求），形状如实。"""
        sid = self.store.add_patrol_source("坏源", "ftp://invalid.example.com/rss")
        resp = self.client.post(f"/api/platform/sources/{sid}/test",
                                json={"query": "自来水"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["item_count"], 0)
        self.assertEqual(data["sample_titles"], [])
        self.assertIn("url_invalid", data["error"])
        # 整个 body 省略也合法（query 可空）
        nobody = self.client.post(f"/api/platform/sources/{sid}/test")
        self.assertEqual(nobody.status_code, 200)
        self.assertFalse(nobody.json()["ok"])
        # 源不存在 → 404
        missing = self.client.post("/api/platform/sources/999/test", json={})
        self.assertEqual(missing.status_code, 404)

    def test_source_test_endpoint_mocked_success(self):
        """试运行成功形状：ok / item_count / 前 3 条样本标题 / error 空。"""
        sid = self.store.add_patrol_source("新华网", "https://www.xinhuanet.com/rss",
                                           note="官方通报")
        fake = _FakeResult([_FakeCandidate("标题一"), _FakeCandidate("标题二"),
                            _FakeCandidate("标题三"), _FakeCandidate("标题四")])
        with mock.patch("mylocalai.platform.sources.PatrolSourceProvider") as provider:
            provider.return_value.test_source.return_value = fake
            resp = self.client.post(f"/api/platform/sources/{sid}/test", json={})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["item_count"], 4)
        self.assertEqual(data["sample_titles"], ["标题一", "标题二", "标题三"])
        self.assertEqual(data["error"], "")
        # query 缺省 → 用源名；k=5
        args, kwargs = provider.return_value.test_source.call_args
        self.assertEqual(args[1], "新华网")
        self.assertEqual(kwargs.get("k"), 5)

    def test_source_test_endpoint_degraded_mocked(self):
        sid = self.store.add_patrol_source("挂掉的源", "https://down.example.com/rss")
        with mock.patch("mylocalai.platform.sources.PatrolSourceProvider") as provider:
            provider.return_value.test_source.return_value = _FakeResult(
                [], True, "挂掉的源: http_500")
            resp = self.client.post(f"/api/platform/sources/{sid}/test",
                                    json={"query": "x"})
        data = resp.json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["item_count"], 0)
        self.assertIn("http_500", data["error"])

    def test_source_test_endpoint_alias_path(self):
        """契约也写作 POST /sources/{id}：与 /test 同一实现、同一形状。"""
        sid = self.store.add_patrol_source("新华网", "https://www.xinhuanet.com/rss")
        fake = _FakeResult([_FakeCandidate("标题甲"), _FakeCandidate("标题乙")])
        with mock.patch("mylocalai.platform.sources.PatrolSourceProvider") as provider:
            provider.return_value.test_source.return_value = fake
            resp = self.client.post(f"/api/platform/sources/{sid}",
                                    json={"query": "自来水"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["sample_titles"], ["标题甲", "标题乙"])

    def test_watch_domain_put(self):
        qid = self.store.add_watch_query("自来水 投毒")
        # 先造一个推断缓存：手设领域必须把它清掉（用户手改即废陈旧推断）
        self.assertTrue(self.store.set_inferred_domain(
            qid, "finance", "2026-11-21T10:00:00+08:00"))
        ok = self.client.put(f"/api/platform/watch/{qid}",
                             json={"domain": "public_health"})
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()["updated"])
        row = self.store.get_watch_query(qid)
        self.assertEqual(row["domain"], "public_health")
        self.assertEqual(row["inferred_domain"], "")
        self.assertEqual(row["inferred_at"], "")
        # 空领域 = 恢复自动推断（合法，不是 400）
        auto = self.client.put(f"/api/platform/watch/{qid}", json={"domain": ""})
        self.assertEqual(auto.status_code, 200)
        self.assertEqual(self.store.get_watch_query(qid)["domain"], "")
        # 领域 id 非法 → 400（不自造领域）
        bad = self.client.put(f"/api/platform/watch/{qid}",
                              json={"domain": "not_a_domain"})
        self.assertEqual(bad.status_code, 400)
        # 监控词不存在 → 404
        missing = self.client.put("/api/platform/watch/999",
                                  json={"domain": "finance"})
        self.assertEqual(missing.status_code, 404)

    def test_feed_entry_topic_domain_columns(self):
        """领域列自洽：feed_entries.domain 是 URL 主机域，领域列叫 topic_domain
        （v7 契约修正：UI 读 topic_domain / topic_domain_source，不读 domain）。"""
        qid = self.store.add_watch_query("自来水")
        with_domain = self.store.add_feed_entry(
            query_id=qid, title="通报一", url="https://news.example.com/1",
            domain="news.example.com", domain_tier="reliable",
            topic_domain="public_health", topic_domain_source="user")
        self.assertIsInstance(with_domain, int)
        self.store.add_feed_entry(query_id=qid, title="通报二",
                                  url="https://news.example.com/2")
        rows = {e["id"]: e for e in
                self.client.get("/api/platform/feed").json()["entries"]}
        hit = rows[with_domain]
        self.assertEqual(hit["domain"], "news.example.com")      # 主机域
        self.assertEqual(hit["topic_domain"], "public_health")   # 领域
        self.assertEqual(hit["topic_domain_source"], "user")
        blank = [e for e in rows.values() if e["topic_domain"] == ""]
        self.assertEqual(len(blank), 1, "无领域条目的两列应为空串（不猜）")
        self.assertEqual(blank[0]["topic_domain_source"], "")


class TestPlatformFrontendConsistency(unittest.TestCase):
    """前后端自洽（沿 test_website_chat 模式）：platform.js 的每个接口路径/
    元素 id/动态 class 都有落点；index.html 引用齐全。

    方案 G（热榜/新闻信息流）之后另锁结构契约：通栏 Tab、筛选 chips、
    管理抽屉、48 个点名核心 id（含 v7 信息源区与监控词领域下拉/编辑态、
    巡查进度条），
    以及旧版「面板栈 + 预警横幅」零残留。
    """

    @classmethod
    def setUpClass(cls) -> None:
        try:
            from fastapi import FastAPI
            from fastapi.testclient import TestClient
            from mylocalai.web import platform_api
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"无法导入 platform_api: {type(exc).__name__}: {exc}")
        cls.js = _read_static("platform.js")
        cls.css = _read_static("platform.css")
        cls.cards_js = _read_static("cards.js")
        cls.html = _read_static("index.html")
        # 路由权威来源：自建最小 app 挂 platform_router（与真 app 同一条 router
        # 对象；真 app 的应用级挂载断言在 TestPlatformAppMounting）。
        _standalone = FastAPI()
        _standalone.include_router(platform_api.router)
        cls._openapi_paths = set(_standalone.openapi().get("paths", {}))

    def test_api_paths_exist_in_routes(self):
        """platform.js 的每个 /api/* 路径都在被测 router 的路由表里。

        路由收集走 openapi()：FastAPI 的 include_router 只挂 _IncludedRouter
        对象（无 path/routes 属性），app.routes 内查看不到 included router 的
        端点；openapi 的 paths 是全量权威来源。
        """
        paths = set(re.findall(r'"(/api/[a-z/{}/]+)"', self.js))
        self.assertTrue(paths, "没从 platform.js 里解析到 API 路径")
        missing = [p for p in sorted(paths) if p not in self._openapi_paths]
        self.assertEqual(missing, [], f"platform.js 引用了后端不存在的接口：{missing}")
        # 契约先行项已闭环：巡检报告两端点（列表 + 单轮）真的在路由表里
        self.assertIn("/api/platform/reports", paths)
        self.assertIn("/api/platform/reports", self._openapi_paths)

    def test_dynamic_platform_classes_have_css(self):
        """动态拼出的平台 class 必须在 platform.css 有定义（platform.js ↔ css
        两侧自洽；index.html 骨架侧的结构契约在 test_platform_view_structure）。"""
        used = set(re.findall(r'platform-[a-z-]+', self.js))
        defined = set(re.findall(r'\.((?:chat-)?platform-[a-z-]+)', self.css))
        missing = sorted(c for c in used if c not in defined)
        self.assertEqual(missing, [], f"JS 用了 platform.css 未定义的类：{missing}")
        # 两边都该真的拼了类，否则这条断言是空转
        self.assertIn("platform-feed-item", used)
        # v7 新增动态 class：JS 真拼了、CSS 也真有定义（不许无样式裸奔）
        js_only = ("platform-source-op", "platform-source-off",
                   "platform-source-name", "platform-source-url",
                   "platform-source-hint-error",
                   "platform-watch-domain", "platform-watch-domain-inferred",
                   "platform-watch-editing",
                   "platform-feed-domain-user", "platform-feed-domain-inferred",
                   "platform-feed-domain-infer-mark")
        for cls in js_only:
            self.assertIn(cls, used, f"platform.js 没用上 v7 新类 .{cls}")
            self.assertIn(cls, defined, f"platform.css 缺 .{cls} 定义")

    def test_domain_and_source_plumbing(self):
        """v7 前后端接线：领域徽章读 topic_domain/topic_domain_source（不是 domain），
        监控词徽章读 domain/inferred_domain，信息源六件套 id 都被 JS 接线。"""
        # 信息流领域徽章：字段名契约（domain 是主机域，领域列叫 topic_domain）
        self.assertIn("feedDomainBadgeHtml(e.topic_domain, e.topic_domain_source)", self.js)
        self.assertIn('src === "user"', self.js)
        self.assertIn("inferred_text", self.js)
        self.assertIn("inferred_history", self.js)
        # 监控词行徽章：手设领域 / 推断缓存
        self.assertIn("watchDomainBadgeHtml", self.js)
        self.assertIn("inferred_domain", self.js)
        # 深查状态徽章/详情依服务端 deep_status/deep_reason；不从热度或阈值推断。
        for state in ("not_triggered", "budget_exhausted", "deadline_exhausted",
                      "failed", "degraded", "completed"):
            self.assertIn(f"{state}: {{ label:", self.js)
        self.assertIn("e.deep_status", self.js)
        self.assertIn("e.deep_reason", self.js)
        self.assertIn("深查原因未知（旧数据未记录该字段）", self.js)
        # 信息源 CRUD + 试运行接线
        self.assertIn("loadSources", self.js)
        self.assertIn("renderSources", self.js)
        self.assertIn("addSource", self.js)
        self.assertIn("updateSource", self.js)
        self.assertIn("toggleSource", self.js)
        self.assertIn("deleteSource", self.js)
        self.assertIn("testSource", self.js)
        self.assertIn("/${sid}/test", self.js)          # 模板串：PLATFORM_API.sources}/{sid}/test
        # 巡检报告路：加载器 + 渲染器 + 失败重试都在场（契约先行项的接线留痕）
        self.assertIn("loadReport", self.js)
        self.assertIn("renderReport", self.js)
        self.assertIn("reportLoadFailed", self.js)
        # 状态先取，报告随后按 last_scan.scan_id 精确加载，避免混入其它轮次。
        block = re.search(r"async function refreshAll\(\)\s*\{(.*?)\n  \}", self.js, re.S)
        self.assertIsNotNone(block, "platform.js 里找不到 refreshAll")
        for loader in ("loadStatus()", "loadWarnings()", "loadWatch()",
                       "loadFeed()", "loadScans()", "loadSources()"):
            self.assertIn(loader, block.group(1),
                          f"refreshAll 的并行加载少了 {loader}（单路失败静默）")
        self.assertIn("loadReport(scanId)", block.group(1))
        self.assertIn("status.last_scan.scan_id", block.group(1))
        self.assertIn("${PLATFORM_API.reports}/${encodeURIComponent(scanId)}", self.js)
        self.assertIn("resp.status === 404", self.js)
        self.assertIn("Promise.all(", block.group(1))

    def test_topic_feed_and_six_section_report_renderer_wired(self):
        """信息流话题标签与六模块报告的静态 renderer 接线不可回退。"""
        # 新 feed API 可直接给 topics 分组，也给扁平条目 query_text；JS 两路
        # 都接入，并通过 query_id 关联分组，保证旧/新 API 形状可兼容。
        self.assertIn("data && data.topics", self.js)
        self.assertIn("row.query_text", self.js)
        self.assertIn("query_text:", self.js)
        self.assertIn("topicById.get(String(row.query_id))", self.js)
        self.assertIn('e.query_text || e.query_label || e.query', self.js)
        self.assertIn('Array.isArray(feedData.topics)', self.js)
        self.assertIn('groups.map((group)', self.js)
        self.assertIn('class="patrol-feed-topic-group"', self.js)
        self.assertIn('class="patrol-topic-accordion"', self.js)
        self.assertIn('group.entries.map((entry) => feedEntryHtml(entry, false))', self.js)
        self.assertIn('className = "patrol-report-topic-accordion"', self.js)
        self.assertIn('JSON.stringify({ query_id: Number(selectedTopic) })', self.js)

        # 六模块报告实际渲染到 platformReportSections，而不是仅有 prompt 文案。
        self.assertIn('sections.id = "platformReportSections"', self.js)
        self.assertIn('const root = $("#platformReportSections")', self.js)
        headings = (
            "1. 标题与基本信息",
            "2. 执行摘要：核心结论、关键发现与主要建议",
            "3. 数据来源与范围口径",
            "4. 核心信息总结：事实与观点分开",
            "5. 分析洞察",
            "6. 风险与局限",
        )
        for heading in headings:
            self.assertIn(f'reportSection(root, "{heading}")', self.js,
                          f"platform.js 缺少报告模块标题：{heading}")

        # 核心事实与洞察都要按 topic 分块；摘要结论/发现需按 query 同话题聚合。
        self.assertIn("(Array.isArray(core.topics) ? core.topics : []).forEach((topic)",
                      self.js)
        self.assertIn("(Array.isArray(insight.topics) ? insight.topics : []).forEach((topic)",
                      self.js)
        self.assertIn('[["关键结论", conclusions], ["关键发现", findings]]', self.js)
        self.assertIn('const changes = core.changes && typeof core.changes === "object"', self.js)
        self.assertIn('const metrics = topic.metrics && typeof topic.metrics === "object"', self.js)
        self.assertIn('reportLine(block, "核心数据"', self.js)
        self.assertIn('reportLine(s4, "与上一轮主要变化"', self.js)
        self.assertIn('exec.summary || payload.summary', self.js)
        self.assertIn('reportList(s2, "主要建议"', self.js)
        self.assertIn('topic.key_events', self.js)
        self.assertIn('重点事件/条目（按风险与 E 排序，非事件聚类）', self.js)
        # llm_status=ok 但六类洞察全空：给明确说明，不显示成“模型不可用”也不摆空标题。
        self.assertIn(
            'const insightKeys = ["trends", "comparisons", "causes", "impacts", "problems", "opportunities"]',
            self.js)
        self.assertIn("本轮模型调用成功，但该话题六类洞察均未给出有依据的条目", self.js)
        # 报告契约 v2（.tmp/p0p1-contract.md 第 7 节）：状态中文、代码兜底叙事、
        # comparison、来源 tier、发布跨度/首次收录、深查拆分、事件卡、notices/deep_summary。
        self.assertIn('reportLine(s1, "巡检状态", SCAN_STATUS[rawScanStatus]', self.js)
        self.assertNotIn('reportLine(s1, "巡检状态", basic.scan_status || payload.scan_status)', self.js)
        self.assertIn('叙述总结未生成（${narrativeReason}）', self.js)
        self.assertIn("以下摘要、结论、发现与建议为代码兜底摘要", self.js)
        self.assertIn('const recommendations = exec.main_recommendations || payload.followups;', self.js)
        self.assertIn('const comparisonInfo = buildComparisonText(core, payload, counts, changes);', self.js)
        self.assertIn('if (comparisonInfo.scope) reportLine(s4, "对比范围", comparisonInfo.scope);', self.js)
        self.assertIn("范围已变化", self.js)
        self.assertIn("减少 ${Math.abs(d)} 次", self.js)
        self.assertNotIn('降级 ${changes.degraded_delta', self.js)
        self.assertIn('E=${eText}（话题级）', self.js)
        self.assertIn('fmtGrowthText(metrics)', self.js)
        self.assertIn("no_baseline: \"暂无基准\"", self.js)
        self.assertIn("最高话题级传播风险 ${risk}", self.js)
        self.assertIn('命中 ${metrics.hits', self.js)
        self.assertIn('深查执行 ${deepObj.executed', self.js)
        self.assertIn('有效核查 ${deepObj.with_claim', self.js)
        self.assertIn('reportSourceDetails(s3, scope)', self.js)
        self.assertIn('reportTimeScope(s3, scope)', self.js)
        self.assertIn('"发布跨度"', self.js)
        self.assertIn('"本轮首次收录"', self.js)
        self.assertIn('命中 ${s.candidate_hits', self.js)
        self.assertIn('reportFactList(block, "来源记录（非独立核验）", topic.facts)', self.js)
        self.assertIn("原文摘要", self.js)
        self.assertIn("tierBadge(f.source_tier", self.js)
        self.assertIn('DEEP_STATUS[String(f.deep_status || "")]', self.js)
        self.assertIn('Array.isArray(topic.events)', self.js)
        self.assertIn('reportEventList(block, topic.events, topic.facts, tierLookup)', self.js)
        self.assertIn('事件卡（按事件聚合，非事实核验）', self.js)
        self.assertIn('成员条目与原文摘要', self.js)
        self.assertIn('reportSourceItems(block, "观点/解释", topic.opinions, narrativeOk)', self.js)
        self.assertIn("reportSourceItems(block, label, rows, narrativeOk)", self.js)
        self.assertNotIn('llmStatus === "ok" ? topic.opinions : []', self.js)
        self.assertIn('"代码兜底"', self.js)
        self.assertIn('reportNoticeList(s6, "通知与降级提示", limits.notices)', self.js)
        self.assertIn('renderDeepSummary(s6, limits, counts)', self.js)
        self.assertIn('Array.isArray(limits.data_gaps) ? limits.data_gaps : payload.gaps', self.js)
        self.assertIn('风险分布（话题级传播风险）', self.js)
        # 旧 payload 兼容分支仍在：changes+counts 反推、key_events 兜底。
        self.assertIn('"candidates_delta"', self.js)
        self.assertIn('"degraded_delta"', self.js)
        self.assertIn("legacy[key] = {", self.js)
        self.assertIn("重点事件/条目（按风险与 E 排序，非事件聚类）", self.js)

    def test_scan_progress_bar_and_poll_timeout_wired(self):
        """巡查进度条：HTML aria 契约 + 后端真实字段渲染 + 隐藏/复位 + 轮询覆盖 10min 报告。"""
        # HTML：role=progressbar + 取值域/当前值 + 标签；默认 hidden，纯 DOM 节点。
        self.assertIn('id="platformScanProgress"', self.html)
        self.assertIn('role="progressbar"', self.html)
        self.assertIn('aria-valuemin="0"', self.html)
        self.assertIn('aria-valuemax="100"', self.html)
        self.assertIn('aria-valuenow="0"', self.html)
        self.assertIn('aria-label="巡查进度"', self.html)
        for element_id in ("platformScanProgressLabel", "platformScanProgressPercent",
                           "platformScanProgressElapsed", "platformScanProgressBar",
                           "platformScanProgressDetail"):
            self.assertIn(f'id="{element_id}"', self.html)
        # JS：真实阶段兜底、后端字段使用、aria 更新、无进度隐藏复位。
        self.assertIn("function renderScanProgress(progress)", self.js)
        self.assertIn("function formatProgressElapsed(elapsedS)", self.js)
        self.assertIn("const SCAN_PROGRESS_STAGES = {", self.js)
        for stage in ("preparing", "collecting", "verifying", "reporting", "finishing"):
            self.assertIn(f'{stage}: "', self.js)
        self.assertIn('renderScanProgress(busy ? status.progress : null)', self.js)
        self.assertIn('box.classList.add("hidden")', self.js)
        self.assertIn('box.setAttribute("aria-valuenow", String(pct))', self.js)
        self.assertIn('bar.style.width = `${pct}%`', self.js)
        self.assertIn("progress.elapsed_s", self.js)
        self.assertIn("progress.detail", self.js)
        self.assertIn("status.scan_in_progress && !scanPollTimer && !scanPollTimedOut", self.js)
        self.assertIn("renderScanProgress({ stage: \"preparing\"", self.js)
        # 轮询超时必须覆盖 10min 报告阶段（600s），留足扫描+报告余量。
        timeout = re.search(r"const SCAN_POLL_TIMEOUT_MS = (\d+);", self.js)
        self.assertIsNotNone(timeout, "platform.js 缺 SCAN_POLL_TIMEOUT_MS")
        self.assertGreaterEqual(int(timeout.group(1)), 600000)
        # 样式：进度条/轨道/详情均有 platform.css 定义，移动端允许换行/折行。
        for cls in ("platform-scan-progress", "platform-scan-progress-head",
                    "platform-scan-progress-label", "platform-scan-progress-percent",
                    "platform-scan-progress-elapsed", "platform-scan-progress-track",
                    "platform-scan-progress-detail"):
            self.assertIn(f".{cls}", self.css)
        self.assertIn("overflow-wrap: anywhere", self.css)

    def test_cards_platform_classes_have_css(self):
        """cards.js 的 renderPlatform（对话里的平台卡）用的 platform-* 类必须
        在 platform.css 有定义（前端自洽：不许无样式裸奔）；renderPlatform 也
        真接进了 renderCard 分发与 window.ChatCards 导出——否则平台卡会落成
        结论卡兜底渲染。"""
        used = set(re.findall(r'(?:chat-)?platform-[a-z-]+', self.cards_js))
        defined = set(re.findall(r'\.((?:chat-)?platform-[a-z-]+)', self.css))
        missing = sorted(c for c in used if c not in defined)
        self.assertEqual(missing, [], f"cards.js 用了 platform.css 未定义的类：{missing}")
        self.assertTrue(used, "cards.js 里没解析到 platform-* 类（断言空转）")
        self.assertIn("renderPlatform", self.cards_js)
        self.assertIn('type === "platform"', self.cards_js)
        self.assertIn("renderPlatform,", self.cards_js)     # window.ChatCards 导出

    def test_risk_levels_match_backend(self):
        """前端档位集合 = 后端 risk.LEVELS（换档位必须两端同步）。

        按 platform.js 里 RISK_LEVELS 的实际写法取键与中文名：
        `notice: { label: "关注", cls: "gray" },`。展示名是 risk.LEVEL_LABELS
        的口径，也不许前端悄悄改字。
        """
        from mylocalai.platform.risk import LEVELS, LEVEL_LABELS
        block = re.search(r"const RISK_LEVELS\s*=\s*\{(.*?)\};", self.js, re.S)
        self.assertIsNotNone(block, "platform.js 里找不到 RISK_LEVELS 定义")
        pairs = re.findall(r"(\w+)\s*:\s*\{\s*label:\s*\"([^\"]+)\"", block.group(1))
        js_levels = {key for key, _ in pairs}
        js_labels = dict(pairs)
        self.assertEqual(js_levels, set(LEVELS),
                         f"platform.js RISK_LEVELS 键集合与后端不一致：{sorted(js_levels)}")
        self.assertEqual(js_labels, dict(LEVEL_LABELS),
                         f"platform.js RISK_LEVELS 展示名与 risk.LEVEL_LABELS 不一致：{js_labels}")

    def test_platform_static_assets_wired(self):
        """index.html 必须真的引用 platform.css / platform.js（接线留痕）。"""
        for ref in ('href="static/platform.css"', 'src="static/platform.js"'):
            self.assertIn(ref, self.html, f"index.html 缺少静态文件引用 {ref}")
        # 通栏主 Tab 的样式落在 platform.css（main-tab* 家族）
        css_classes = set(re.findall(r"\.((?:chat-)?platform-[a-z-]+|main-tab[a-z-]*)",
                                     self.css))
        for cls in ("main-tabs", "main-tab"):
            self.assertIn(cls, css_classes, f"platform.css 缺 .{cls} 定义")

    def test_platform_view_structure(self):
        """方案 G 结构契约 + 通栏 Tab 切换接线 + 巡检报告卡骨架。

        结构：通栏 Tab（mainTabs：navChat/navPlatform）→ 平台视图主容器 →
        状态摘要条 → 筛选 chips → 信息流 → 巡检报告卡 → 空态双引导 → 右侧
        管理抽屉（信息源 / 监控词[领域下拉+编辑态] / 巡检记录 / 授权引导）。
        旧版「面板栈 + 预警横幅」遗留标记一处不留；视图是显隐切换（都留在
        DOM），不是销毁重建。清单与 docs/监测平台规格-2026-11-20.md §7、
        README「监测平台」章节同口径；改 UI 骨架必须三处一起改。
        """
        # ① 41 个点名核心 id 全部有落点（改 UI 骨架必须三处一起改）
        missing = [i for i in PLATFORM_CORE_IDS if f'id="{i}"' not in self.html]
        self.assertEqual(missing, [], f"index.html 缺核心元素 id: {missing}")
        # ② 筛选 chips 的 data-risk 取值符合契约（"" / high,urgent / suspect / notice）
        risks = re.findall(r'data-risk="([^"]*)"', self.html)
        self.assertEqual(risks, list(PLATFORM_FILTER_RISKS),
                         f"index.html 筛选 chips 不符合契约：{risks}")
        # ③ 旧版遗留标记零残留
        leftovers = [m for m in PLATFORM_LEGACY_MARKERS if m in self.html]
        self.assertEqual(leftovers, [], f"index.html 残留旧版标记: {leftovers}")
        # ④ 通栏 Tab 切换接线：恰两个视图按钮 + platform.js 接管显隐
        self.assertIn('class="main-tabs"', self.html)
        self.assertEqual(len(re.findall(r'class="main-tab[ "]', self.html)), 2,
                         "通栏 Tab 应恰有两个视图按钮（对话 / 监测平台）")
        self.assertIn('id="platformView"', self.html)
        self.assertIn("platformView", self.js)
        self.assertIn("navPlatform", self.js)
        # 骨架不完整（导航缺失）时安静退出，不抛错
        self.assertIn("return;", self.js)


class TestPlatformAppMounting(unittest.TestCase):
    """应用级挂载守护（2026-11-24「触发失败：HTTP 404」回归）。

    platform_router 必须被 web/app.py include 进真 app——漏挂时前端
    platform.js 的每个 /api/platform/* 请求都是 404（用户侧现象即
    「触发失败：HTTP 404」），而单 router 自建 app 的端点测试照旧全绿，
    抓不到这类"接了一半"的回归。照 tests/test_models_ui.py 的
    test_app_includes_models_router 先例：源码级断言 + 真 app 路由核对。
    """

    APP_PY = ROOT / "src" / "mylocalai" / "web" / "app.py"

    @classmethod
    def setUpClass(cls) -> None:
        try:
            import app as webapp  # noqa: F401  只为拿到真 app 的路由表
        except Exception as exc:  # noqa: BLE001  fastapi 缺失/导入失败时跳过
            raise unittest.SkipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        cls.webapp = webapp

    def test_app_source_includes_platform_router(self):
        """源码级：app.py 引用 platform_api 且 include_router 挂进 FastAPI app。"""
        source = self.APP_PY.read_text(encoding="utf-8")
        self.assertIn("platform_api", source, "app.py 没有引用 web/platform_api.py")
        self.assertRegex(source, r"include_router\([^)]*platform",
                         "app.py 没有把 platform 路由 include 进 FastAPI app")

    def test_platform_paths_registered_in_app(self):
        """/api/platform/* 真的出现在真 app 的路由表里（应用级最终口径）。

        走 openapi() 的 paths：include_router 后 included router 的端点在
        app.routes 里的可见性随 FastAPI 版本而变，openapi 的 paths 是全量
        权威来源。前端 PLATFORM_API 的 9 个路径一个不许少。
        """
        paths = set(self.webapp.app.openapi().get("paths", {}))
        expected = {"/api/platform/status", "/api/platform/feed",
                    "/api/platform/warnings", "/api/platform/watch",
                    "/api/platform/scan", "/api/platform/scans",
                    "/api/platform/domains", "/api/platform/sources",
                    "/api/platform/reports"}
        missing = sorted(p for p in expected if p not in paths)
        self.assertEqual(missing, [], f"真 app 未注册平台接口: {missing}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
