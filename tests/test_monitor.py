# -*- coding: utf-8 -*-
"""领域监测订阅离线测试（专业用户 B · 阶段 3）：存储 / 变化摘要 / 编排 / API / 调度。

全部离线：检索与快照打桩，不联网、不调真实 LLM。
运行（项目根目录下）：
    .venv/Scripts/python.exe -X utf8 -m unittest tests.test_monitor -v
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src" / "mylocalai" / "web"))   # 让 `import app` 能找到 web/app.py

from mylocalai.core.privacy import DEFAULT_PREFERENCES, PrivacyPreferences  # noqa: E402


def _prefs(*, search=True) -> PrivacyPreferences:
    data = json.loads(json.dumps(DEFAULT_PREFERENCES))
    data["save_enabled"] = {"results": True, "raw_input": True, "external_cache": True}
    data["external_processing_enabled"] = search
    data["external_processing_providers"] = ["public-search"] if search else []
    return PrivacyPreferences(data)


def _search_payload(urls, domain_scoped=False):
    results = [{"url": u, "title": f"标题{i}", "snippet": "摘要",
                "domain": u.split("/")[2], "domain_tier": "门户",
                "source_kind": "非官方（门户）", "date": None}
               for i, u in enumerate(urls)]
    out = {"query": "q", "results": results, "engines": {"360": {"ok": True, "count": len(urls)}}}
    if domain_scoped:
        out["domain_scope_applied"] = True
    return out


class MonitorTestBase(unittest.TestCase):
    def setUp(self):
        from mylocalai.dossier.service import DossierService
        from mylocalai.dossier.store import DossierStore
        from mylocalai.dossier.subscriptions import SubscriptionStore
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = Path(self.tmp.name) / "app.db"
        self.store = SubscriptionStore(db)
        self.addCleanup(self.store.close)
        self.dossiers = DossierService(DossierStore(db), privacy=_prefs())
        self.addCleanup(self.dossiers.close)
        self.profile_id = self.store.active_profile_id()

    def make_sub(self, topic="某地自来水", keywords=None, domains=None, freq=3600):
        return self.store.create_subscription(topic, keywords or [], domains or [], freq,
                                              profile_id=self.profile_id)


# ---------------------------------------------------------------------------
# A. 存储
# ---------------------------------------------------------------------------

class TestSubscriptionStore(MonitorTestBase):
    def test_crud_and_due(self):
        """建/查/改/列/删 + 首跑时间 = created_at + frequency_s + due 计算。"""
        from datetime import datetime
        sub_id = self.make_sub()
        row = self.store.get_subscription(sub_id)
        self.assertEqual((row["topic"], row["enabled"], row["frequency_s"]),
                         ("某地自来水", True, 3600))
        self.assertIsNotNone(row["next_run_at"])
        # BUG-08（计划第五节决策 1 / 契约 §8）：新建订阅首跑时间 =
        # 创建时间 + frequency_s，不再"创建即到期"。
        created = datetime.fromisoformat(row["created_at"])
        first_run = datetime.fromisoformat(row["next_run_at"])
        self.assertEqual((first_run - created).total_seconds(), 3600)
        # 创建时刻尚未到期（旧行为是创建即到期）
        self.assertEqual(self.store.due_subscriptions(row["created_at"]), [])
        # 到了首跑时间才到期
        due_at = first_run.isoformat(timespec="seconds")
        self.assertEqual([s["id"] for s in self.store.due_subscriptions(due_at)], [sub_id])
        self.assertEqual(self.store.due_subscriptions("2999-01-01T00:00:00+08:00"), [row])
        self.assertEqual(self.store.due_subscriptions("2000-01-01T00:00:00+08:00"), [])
        updated = self.store.update_subscription(sub_id, frequency_s=600, enabled=False)
        self.assertEqual((updated["frequency_s"], updated["enabled"]), (600, False))
        self.assertEqual(self.store.due_subscriptions("2999-01-01T00:00:00+08:00"), [])
        listed = self.store.list_subscriptions(profile_id=self.profile_id)
        self.assertEqual([s["id"] for s in listed], [sub_id])
        self.store.delete_subscription(sub_id)
        self.assertIsNone(self.store.get_subscription(sub_id))

    def test_profile_scoping(self):
        """订阅按工作区分家。"""
        from mylocalai.dossier.profiles import ProfileStore
        profiles = ProfileStore(Path(self.tmp.name) / "app.db")
        self.addCleanup(profiles.close)
        other = profiles.create_profile("other-mon", "别区", "monitor")
        mine = self.make_sub()
        theirs = self.make_sub(topic="别区主题")
        # update 不放行 profile_id，直接改库造一个别区订阅（等价迁移/内部路径）
        with self.store._lock, self.store._conn:
            self.store._conn.execute("UPDATE subscriptions SET profile_id = ? WHERE id = ?",
                                     (other, theirs))
        self.assertEqual([s["id"] for s in self.store.list_subscriptions(
            profile_id=self.profile_id)], [mine])
        self.assertEqual([s["id"] for s in self.store.list_subscriptions(
            profile_id=other)], [theirs])
        self.assertEqual(self.store.subscription_profile_id(theirs), other)

    def test_runs_record(self):
        """运行记录 start/finish + summary 还原。"""
        sub_id = self.make_sub()
        run_id = self.store.start_run(sub_id)
        self.store.finish_run(run_id, "ok", results_count=3, new_count=1,
                              summary={"new_urls": ["https://a.com/1"]})
        runs = self.store.runs(sub_id)
        self.assertEqual(len(runs), 1)
        self.assertEqual((runs[0]["status"], runs[0]["results_count"], runs[0]["new_count"]),
                         ("ok", 3, 1))
        self.assertEqual(runs[0]["summary"]["new_urls"], ["https://a.com/1"])

    def test_start_run_accepts_trigger_time(self):
        """P2-10：started_at 用调用方传入的实际触发时刻；created_at 才是建行时刻。"""
        sub_id = self.make_sub()
        triggered = "2026-01-01T00:00:00+08:00"
        run_id = self.store.start_run(sub_id, started_at=triggered)
        row = self.store.runs(sub_id)[0]
        self.assertEqual(row["id"], run_id)
        self.assertEqual(row["started_at"], triggered)
        self.assertNotEqual(row["created_at"], triggered)   # 建行时刻是真实 now
        # 不传时退回 now（旧行为不变）
        self.store.start_run(sub_id)
        self.assertNotEqual(self.store.runs(sub_id)[0]["started_at"], "")


# ---------------------------------------------------------------------------
# B. 变化摘要（纯函数）
# ---------------------------------------------------------------------------

class TestChangeSummary(unittest.TestCase):
    def test_url_diff_and_e_delta(self):
        """URL 差集 + E 分首末差；缺 E 时 delta 为 None（不编）。"""
        from mylocalai.assistant.tools_monitor import change_summary
        s = change_summary(["https://a.com/1", "https://b.com/2"],
                           ["https://b.com/2", "https://c.com/3"],
                           prev_e=40.0, new_e=55.5)
        self.assertEqual(s["new_urls"], ["https://c.com/3"])
        self.assertEqual(s["removed_urls"], ["https://a.com/1"])
        self.assertEqual(s["e_delta"], 15.5)
        s2 = change_summary(None, ["https://a.com/1"])
        self.assertEqual(s2["new_urls"], ["https://a.com/1"])
        self.assertIsNone(s2["e_delta"])

    def test_normalizes_urls(self):
        """URL 归一（去尾斜杠/小写主机）后比对，避免同一页面算两条。"""
        from mylocalai.assistant.tools_monitor import change_summary
        s = change_summary(["https://A.com/1/"], ["https://a.com/1"])
        self.assertEqual((s["new_urls"], s["removed_urls"]), ([], []))


# ---------------------------------------------------------------------------
# C. 编排（run_subscription）
# ---------------------------------------------------------------------------

class TestRunSubscription(MonitorTestBase):
    def test_blocked_without_authorization_zero_outbound(self):
        """未授权：blocked + 订阅暂停 + search_all 零调用（fail-closed）。"""
        sub_id = self.make_sub()
        sub = self.store.get_subscription(sub_id)
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs(search=False)), \
             mock.patch("mylocalai.retrieval.search.search_all") as search:
            from mylocalai.assistant.tools_monitor import run_subscription
            out = run_subscription(self.store, sub, self.dossiers)
        self.assertEqual(out["status"], "blocked")
        search.assert_not_called()
        row = self.store.get_subscription(sub_id)
        self.assertFalse(row["enabled"])
        self.assertIn("未授权", row["paused_reason"])
        runs = self.store.runs(sub_id)
        self.assertEqual(runs[0]["status"], "blocked")

    def test_authorized_run_stores_evidence_and_advances(self):
        """授权后跑检：证据落监测档案、运行记录、next_run_at 推进、变化摘要。"""
        sub_id = self.make_sub(keywords=["下毒"], domains=["gov.cn"])
        sub = self.store.get_subscription(sub_id)
        urls = ["https://gov.cn/a", "https://news.example/b"]
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=_search_payload(urls, domain_scoped=True)):
            from mylocalai.assistant.tools_monitor import run_subscription
            out = run_subscription(self.store, sub, self.dossiers)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["results_count"], 2)
        self.assertEqual(out["new_count"], 2)
        row = self.store.get_subscription(sub_id)
        self.assertTrue(row["enabled"])
        self.assertNotEqual(row["next_run_at"], row["last_run_at"])   # 推进了
        dossier_id = row["dossier_id"]
        self.assertIsNotNone(dossier_id)
        evidence = self.dossiers.store.evidence(int(dossier_id))
        self.assertEqual(len(evidence), 2)
        self.assertEqual(evidence[0]["batch"], 1)
        # 快照落了（best-effort，保存开关开着）
        self.assertTrue(self.dossiers.store.snapshots(int(dossier_id)))

    def test_second_run_counts_only_new(self):
        """第二轮只把新增 URL 计 new（同一批不再算新）。"""
        sub_id = self.make_sub()
        urls = ["https://gov.cn/a", "https://news.example/b"]
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=_search_payload(urls)):
            from mylocalai.assistant.tools_monitor import run_subscription
            run_subscription(self.store, self.store.get_subscription(sub_id), self.dossiers)
            out2 = run_subscription(self.store, self.store.get_subscription(sub_id),
                                    self.dossiers)
        self.assertEqual(out2["new_count"], 0)
        third_urls = urls + ["https://gov.cn/c"]
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=_search_payload(third_urls)):
            out3 = run_subscription(self.store, self.store.get_subscription(sub_id),
                                    self.dossiers)
        self.assertEqual(out3["new_count"], 1)
        self.assertEqual(out3["summary"]["new_urls"], ["https://gov.cn/c"])

    def test_search_failure_records_error_and_advances(self):
        """检索炸了：error 记录 + next_run_at 仍推进（失败不卡死订阅）。"""
        sub_id = self.make_sub()
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        side_effect=RuntimeError("网络炸了")):
            from mylocalai.assistant.tools_monitor import run_subscription
            out = run_subscription(self.store, self.store.get_subscription(sub_id),
                                   self.dossiers)
        self.assertEqual(out["status"], "error")
        self.assertIn("网络炸了", out["summary"]["reason"])
        row = self.store.get_subscription(sub_id)
        self.assertIsNotNone(row["last_run_at"])

    def test_searchresult_objects_are_processed(self):
        """真实 search_all 返回 SearchResult 对象：不再被整批丢弃（P1-8 根因回归）。"""
        from mylocalai.retrieval.search import SearchResult
        from mylocalai.assistant.tools_monitor import run_subscription
        sub_id = self.make_sub()
        objs = [SearchResult("360", 1, "官方通报", "https://gov.cn/a", "摘要",
                             "2026-12-01", "官方权威"),
                SearchResult("360", 2, "媒体转述", "https://news.example/b", "摘要2")]
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        return_value={"query": "q", "results": objs,
                                      "engines": {"360": {"ok": True, "count": 2}},
                                      "status": "ok"}):
            out = run_subscription(self.store, self.store.get_subscription(sub_id),
                                   self.dossiers)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["results_count"], 2)
        self.assertEqual(len(out["summary"]["urls"]), 2)
        b = out["summary"]["batch"]
        self.assertIsNotNone(b)
        # P2-11：监测证据行 domain 由 URL 现算（SearchResult.to_dict 不带 domain）
        dossier_id = self.store.get_subscription(sub_id)["dossier_id"]
        domains = [e["domain"] for e in self.dossiers.store.evidence(int(dossier_id))]
        self.assertEqual(domains, ["gov.cn", "news.example"])

    def test_zero_results_quality_empty(self):
        """0 结果且检索源正常返回：quality=empty + 中文说明（不是"没发现"）。"""
        from mylocalai.assistant.tools_monitor import run_subscription, change_card
        sub_id = self.make_sub()
        payload = {"query": "q", "results": [], "status": "empty", "degraded_reason": "",
                   "engines": {"fake": {"ok": True, "count": 0, "error": "",
                                        "blocked": False, "reason": ""}}}
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all", return_value=payload):
            out = run_subscription(self.store, self.store.get_subscription(sub_id),
                                   self.dossiers)
        self.assertEqual(out["status"], "ok")            # 运行本身没失败
        self.assertEqual(out["results_count"], 0)
        self.assertEqual(out["summary"]["quality"], "empty")
        self.assertIn("没有命中", out["summary"]["quality_reason"])
        # 运行历史（/runs 数据源）保存同一口径，刷新后还能诊断
        run = self.store.runs(sub_id)[0]
        self.assertEqual(run["summary"]["quality"], "empty")
        self.assertTrue(run["summary"]["quality_reason"])
        # 变化卡（GET /api/subscriptions/{id} 的 card 段）带同样的原因
        card = change_card(self.store.get_subscription(sub_id), run)
        self.assertEqual(card["quality"], "empty")
        self.assertIn("没有命中", card["quality_reason"])

    def test_zero_results_quality_takes_search_status(self):
        """no_sources / all_blocked 等按检索层真实状态给 quality，不笼统写"没抓到"。"""
        from mylocalai.assistant.tools_monitor import run_subscription
        cases = [
            ("no_sources", "没有可用检索源（本次未装配任何后端）"),
            ("all_blocked", "全部检索源被反爬拦截（fake），没有拿到任何结果——这不等于'没有相关发现'"),
            ("all_failed", "所有检索源均失败：fake"),
        ]
        for index, (status, reason) in enumerate(cases):
            sub_id = self.make_sub(topic=f"主题{index}")
            payload = {"query": "q", "results": [], "status": status,
                       "degraded_reason": reason,
                       "engines": {"fake": {"ok": False, "count": 0,
                                            "error": "x" if status == "all_failed" else "",
                                            "blocked": status == "all_blocked",
                                            "reason": reason}}}
            with mock.patch("mylocalai.core.privacy.load_preferences",
                            return_value=_prefs()), \
                 mock.patch("mylocalai.retrieval.search.search_all",
                            return_value=payload):
                out = run_subscription(self.store,
                                       self.store.get_subscription(sub_id),
                                       self.dossiers)
            self.assertEqual(out["summary"]["quality"], status, status)
            self.assertEqual(out["summary"]["quality_reason"], reason, status)

    def test_zero_results_without_search_status_is_honest(self):
        """检索层没给细分状态：只说"确实 0 条 + 未提供细分原因"，不猜。"""
        from mylocalai.assistant.tools_monitor import run_subscription
        sub_id = self.make_sub()
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        return_value={"results": [], "engines": {}}):
            out = run_subscription(self.store, self.store.get_subscription(sub_id),
                                   self.dossiers)
        self.assertEqual(out["summary"]["quality"], "empty")
        self.assertIn("未提供细分原因", out["summary"]["quality_reason"])

    def test_nonzero_results_quality_path_unchanged(self):
        """非 0 结果：quality 仍取检索快照口径，不新增 quality_reason（旧行为不变）。"""
        from mylocalai.assistant.tools_monitor import run_subscription
        sub_id = self.make_sub()
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=_search_payload(["https://gov.cn/a"])):
            out = run_subscription(self.store, self.store.get_subscription(sub_id),
                                   self.dossiers)
        self.assertEqual(out["results_count"], 1)
        self.assertNotIn("quality_reason", out["summary"])
        self.assertNotEqual(out["summary"]["quality"], "")   # 快照质量照旧

    def test_started_at_uses_trigger_time(self):
        """P2-10：run_subscription 传入的触发时刻落进 started_at，不是建行时刻。"""
        from mylocalai.assistant.tools_monitor import run_subscription
        sub_id = self.make_sub()
        triggered = "2026-01-01T00:00:00+08:00"
        payload = {"query": "q", "results": [], "status": "empty",
                   "degraded_reason": "", "engines": {"fake": {"ok": True, "count": 0}}}
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all", return_value=payload):
            run_subscription(self.store, self.store.get_subscription(sub_id),
                             self.dossiers, started_at=triggered)
        run = self.store.runs(sub_id)[0]
        self.assertEqual(run["started_at"], triggered)
        self.assertNotEqual(run["created_at"], triggered)
        self.assertTrue(run["finished_at"])

    def test_change_card_shape(self):
        """变化卡字段齐全（前端消费契约）。"""
        from mylocalai.assistant.tools_monitor import change_card
        card = change_card({"id": 3, "topic": "某地自来水"},
                           {"id": 9, "status": "ok", "results_count": 2, "new_count": 1,
                            "summary": {"new_urls": ["https://a.com/1"], "e_score": 55.0,
                                        "prev_e_score": 40.0, "e_delta": 15.0},
                            "finished_at": "2026-11-20T10:00:00+08:00"})
        self.assertEqual(card["card_type"], "monitor_change")
        self.assertEqual((card["subscription_id"], card["run_id"]), (3, 9))
        self.assertEqual(card["new_urls"], ["https://a.com/1"])
        self.assertEqual(card["e_delta"], 15.0)


# ---------------------------------------------------------------------------
# D. Web API + 调度
# ---------------------------------------------------------------------------

class TestMonitorApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from fastapi.testclient import TestClient
            import app as webapp
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        cls.webapp = webapp
        cls.client = TestClient(webapp.app)

    def setUp(self):
        from mylocalai.dossier.profiles import ProfileStore
        from mylocalai.dossier.service import DossierService
        from mylocalai.dossier.store import DossierStore
        from mylocalai.dossier.subscriptions import SubscriptionStore
        from mylocalai.web import monitor_api
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = Path(self.tmp.name) / "dossier.db"
        self.store = SubscriptionStore(db)
        self.addCleanup(self.store.close)
        self.service = DossierService(DossierStore(db), privacy=_prefs())
        self.addCleanup(self.service.close)
        self.profiles = ProfileStore(db)
        self.addCleanup(self.profiles.close)
        for module, attr, value in (
                (monitor_api, "get_subscription_store", lambda: self.store),
                (monitor_api, "_dossiers_factory", lambda: self.service),
                (self.webapp, "get_dossier_service", lambda: self.service)):
            patcher = mock.patch.object(module, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_create_validation_and_crud(self):
        """新建校验（主题空/频率低/域名多 → 400）+ CRUD + 404。"""
        bad = [
            ({"topic": "", "frequency_s": 3600}, "空主题"),
            ({"topic": "x", "frequency_s": 60}, "频率低"),
            ({"topic": "x", "domains": ["a.com", "b.com", "c.com", "d.com"]}, "域名多"),
            ({"topic": "x", "keywords": [f"k{i}" for i in range(11)]}, "关键词多"),
        ]
        for body, label in bad:
            resp = self.client.post("/api/subscriptions", json=body)
            self.assertEqual(resp.status_code, 400, f"{label} 应 400：{resp.text}")

        created = self.client.post("/api/subscriptions", json={
            "topic": "某地自来水", "keywords": ["下毒"], "domains": ["gov.cn"],
            "frequency_s": 1800}).json()["subscription"]
        self.assertEqual(created["topic"], "某地自来水")
        sid = created["id"]
        listed = self.client.get("/api/subscriptions").json()["subscriptions"]
        self.assertEqual([s["id"] for s in listed], [sid])

        updated = self.client.put(f"/api/subscriptions/{sid}",
                                  json={"frequency_s": 3600}).json()["subscription"]
        self.assertEqual(updated["frequency_s"], 3600)
        paused = self.client.put(f"/api/subscriptions/{sid}",
                                 json={"enabled": False}).json()["subscription"]
        self.assertFalse(paused["enabled"])
        self.assertEqual(self.client.delete(f"/api/subscriptions/{sid}").status_code, 200)
        self.assertEqual(self.client.get(f"/api/subscriptions/{sid}").status_code, 404)
        self.assertEqual(self.client.post("/api/subscriptions", json={
            "topic": "x"}).status_code, 200)

    def test_cross_profile_404(self):
        """订阅属于别的工作区 → 404（详情/运行/删都是）。"""
        other = self.profiles.create_profile("other-mon", "别区", "monitor")
        sid = self.store.create_subscription("别区主题", [], [], 3600, profile_id=other)
        self.assertEqual(self.client.get(f"/api/subscriptions/{sid}").status_code, 404)
        self.assertEqual(self.client.get(f"/api/subscriptions/{sid}/runs").status_code, 404)
        self.assertEqual(self.client.delete(f"/api/subscriptions/{sid}").status_code, 404)

    def test_run_now_and_detail_card(self):
        """立即运行（202）→ 后台跑完 → 详情带变化卡。"""
        created = self.client.post("/api/subscriptions", json={
            "topic": "某地自来水", "domains": ["gov.cn"], "frequency_s": 1800}).json()["subscription"]
        sid = created["id"]
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=_search_payload(["https://gov.cn/a"])):
            resp = self.client.post(f"/api/subscriptions/{sid}/run-now")
            self.assertEqual(resp.status_code, 202)
            # 同步等待后台线程收尾（_running 清空即完成）
            for _ in range(100):
                row = self.store.get_subscription(sid) or {}
                if row.get("last_status") in ("ok", "error", "blocked", "partial"):
                    break
                threading.Event().wait(0.05)
        detail = self.client.get(f"/api/subscriptions/{sid}").json()
        self.assertEqual(detail["subscription"]["last_status"], "ok")
        self.assertEqual(len(detail["runs"]), 1)
        self.assertEqual(detail["card"]["card_type"], "monitor_change")
        self.assertEqual(detail["card"]["results_count"], 1)
        # 重入保护：手动占位后 409
        from mylocalai.web import monitor_api
        with monitor_api._running_lock:
            monitor_api._running.add(sid)
        try:
            self.assertEqual(
                self.client.post(f"/api/subscriptions/{sid}/run-now").status_code, 409)
        finally:
            with monitor_api._running_lock:
                monitor_api._running.discard(sid)


    def test_scheduler_tick_runs_due_only(self):
        """调度 tick：只跑到期订阅；未到期不跑。

        新建订阅首跑 = created + frequency_s（BUG-08），所以这里显式把"到期主题"
        的 next_run_at 拨到过去来构造到期条件。
        """
        from mylocalai.web import monitor_api
        mine = self.store.create_subscription("到期主题", [], [], 3600,
                                              profile_id=self.store.active_profile_id())
        self.store.update_subscription(mine, next_run_at="2000-01-01T00:00:00+08:00")
        future = self.store.create_subscription("未来主题", [], [], 3600,
                                                profile_id=self.store.active_profile_id())
        self.store.update_subscription(future, next_run_at="2999-01-01T00:00:00+08:00")
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=_search_payload(["https://gov.cn/x"])):
            started = monitor_api.scheduler_tick()
        self.assertEqual(started, 1)
        self.assertEqual(self.store.get_subscription(mine)["last_status"], "ok")
        self.assertEqual(self.store.get_subscription(future)["last_status"], "")
        # 再 tick：没有新到期的（刚推进过）
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_prefs()), \
             mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=_search_payload(["https://gov.cn/x"])):
            self.assertEqual(monitor_api.scheduler_tick(), 0)

    def test_scheduler_tick_passes_tick_start_as_started_at(self):
        """P2-10：调度路径 started_at = 本轮 tick 开始时刻。"""
        from mylocalai.web import monitor_api
        sid = self.store.create_subscription("到期主题", [], [], 3600,
                                             profile_id=self.store.active_profile_id())
        self.store.update_subscription(sid, next_run_at="2000-01-01T00:00:00+08:00")
        stamp = "2026-01-01T00:00:00+08:00"
        seen = {}

        def fake_execute(sub_id, sub, token, started_at=None):
            seen["started_at"] = started_at
            monitor_api._finish_run(int(sub_id), token)   # 释放占位，别污染后续用例

        with mock.patch.object(monitor_api, "_execute_run", side_effect=fake_execute):
            started = monitor_api.scheduler_tick(now=stamp)
        self.assertEqual(started, 1)
        self.assertEqual(seen["started_at"], stamp)

    def test_run_now_passes_request_time_as_started_at(self):
        """P2-10：run-now 的 started_at = 请求到达时刻（不是订阅创建时刻）。"""
        from datetime import datetime
        from mylocalai.web import monitor_api
        created = self.client.post("/api/subscriptions", json={
            "topic": "某地自来水", "frequency_s": 1800}).json()["subscription"]
        sid = created["id"]
        self.assertNotEqual(created["created_at"], "")   # 订阅已创建（参照点）
        seen = {}
        done = threading.Event()

        def fake_worker(sub_id, sub, token=None, started_at=None):
            seen["started_at"] = started_at
            seen["token"] = token
            done.set()

        with mock.patch.object(monitor_api, "_run_worker", side_effect=fake_worker):
            resp = self.client.post(f"/api/subscriptions/{sid}/run-now")
        self.assertEqual(resp.status_code, 202)
        self.assertTrue(done.wait(2.0))
        started_at = seen.get("started_at")
        self.assertTrue(started_at)
        delta = abs((datetime.now().astimezone()
                     - datetime.fromisoformat(started_at)).total_seconds())
        self.assertLess(delta, 30)      # 是刚才这次触发，不是创建时间/旧时刻
        # 占位在 fake worker 里没释放：手动清掉，避免污染其他用例
        monitor_api._finish_run(sid, seen.get("token"))


class TestMonitorFrontendStaleResponses(unittest.TestCase):
    """静态接线契约：旧档案/旧订阅的响应不得写入当前详情 UI。"""

    @classmethod
    def setUpClass(cls):
        cls.js = (ROOT / "src" / "mylocalai" / "web" / "static" /
                  "monitor.js").read_text(encoding="utf-8")

    @staticmethod
    def _body(source: str, signature: str) -> str:
        start = source.index(signature)
        brace = source.index("{", start)
        depth = 0
        for index in range(brace, len(source)):
            if source[index] == "{":
                depth += 1
            elif source[index] == "}":
                depth -= 1
                if depth == 0:
                    return source[brace + 1:index]
        raise AssertionError(f"函数体未闭合: {signature}")

    def test_detail_and_runs_responses_are_guarded_before_render(self):
        body = self._body(self.js, "async function loadDetail(id)")
        self.assertIn("const profileGeneration = state.profileGeneration", body)
        self.assertIn("const detailGeneration = ++state.detailGeneration", body)
        self.assertIn("state.selectedId === selectedId", body)
        # 主详情和专用 runs 两条请求都须在使用响应以及最终渲染前复核。
        self.assertGreaterEqual(body.count("if (!isCurrent()) return;"), 5)
        self.assertLess(body.index("if (!isCurrent()) return;"),
                        body.index("renderDetail((data && data.subscription)"))
        self.assertIn("if (!isCurrent()) return;\n        if (runsResp.ok)", body)

    def test_profile_change_invalidates_inflight_detail_generation(self):
        body = self._body(self.js, "function onProfileChanged()")
        self.assertIn("state.profileGeneration += 1", body)
        self.assertIn("state.detailGeneration += 1", body)
        self.assertLess(body.index("state.profileGeneration += 1"),
                        body.index("clearSelection()"))

    def test_reload_discards_stale_profile_response_and_resumes_running_poll(self):
        body = self._body(self.js, "async function reload()")
        self.assertIn("const generation = state.profileGeneration", body)
        self.assertIn("if (generation !== state.profileGeneration || !isMonitor()) return", body)
        self.assertIn('String(sub.last_status || "") === "running"', body)
        self.assertIn("state.runningIds.add(id)", body)
        self.assertIn("startRunPoll(id, 0)", body)
    def test_hiding_monitor_panel_invalidates_old_requests_before_visibility_write(self):
        body = self._body(self.js, "function applyVisibility()")
        self.assertIn("const wasVisible = state.visible", body)
        invalidate = body.index("if (!visible && wasVisible)")
        generation_write = body.index("state.profileGeneration += 1", invalidate)
        visible_write = body.index("state.visible = visible")
        self.assertLess(invalidate, visible_write,
                        "隐藏切换必须先判断旧可见状态，再写入新状态")
        self.assertLess(generation_write, visible_write,
                        "隐藏时应在替换可见状态前推进代次，使旧列表/详情回包失效")
        self.assertIn("state.detailGeneration += 1", body[invalidate:visible_write])


if __name__ == "__main__":
    unittest.main()
