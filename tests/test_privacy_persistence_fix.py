# -*- coding: utf-8 -*-
"""隐私与持久化数据层修复的隔离测试（2026-12-06，子代理 A / task-1）。

覆盖：BUG-01（批次原文/URL 正文按 raw-input 开关落库 + 到期清理）、
BUG-02/05/27（订阅证据服从 external-cache 开关与保留期；主题短元数据界定）、
N3（DossierService / SessionStore / BatchStore 未注入隐私时每个写决策点现取，
PUT 后下一笔写立即生效）、隐私清理 API（预览/执行/幂等/旧库缺表缺列）、
成本存储（SessionStore.record_turn_cost/session_cost、批次条目与汇总对拍）。

全部离线：临时 SQLite + 临时 preferences 文件（env
MYLOCALAI_PRIVACY_PREFERENCES_PATH）+ TestClient + mock，零真实网络/LLM 配额。
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src" / "mylocalai" / "web"))   # 让 `import app` 找到 web/app.py

from mylocalai.core import privacy  # noqa: E402
from mylocalai.core.privacy import (  # noqa: E402
    DATA_CATEGORIES,
    DEFAULT_PREFERENCES,
    PrivacyPreferences,
    _validated,
)

ENV_NAME = "MYLOCALAI_PRIVACY_PREFERENCES_PATH"
PAST = "2000-01-01T00:00:00+00:00"
FUTURE = "2999-01-01T00:00:00+00:00"
NOW = "2026-12-06T12:00:00+00:00"


def _prefs(*, results=False, raw=False, cache=False, external=False,
           providers=None, retention=None) -> dict:
    """构造合法偏好 dict（默认全部关闭 = fail-closed）。"""
    data = copy.deepcopy(DEFAULT_PREFERENCES)
    data["save_enabled"] = {"results": bool(results), "raw_input": bool(raw),
                            "external_cache": bool(cache)}
    if retention:
        data["retention_days"].update(retention)
    data["external_processing_enabled"] = bool(external)
    data["external_processing_providers"] = list(providers or [])
    return data


def _privacy(*, results=True, raw=True, cache=True, external=False,
             providers=None) -> PrivacyPreferences:
    return PrivacyPreferences(_validated(_prefs(
        results=results, raw=raw, cache=cache, external=external, providers=providers)))


def _rules(**batch) -> dict:
    rules = {"batch": {"max_items": 8, "max_item_chars": 8000, "max_total_chars": 64000,
                       "item_deadline_s": 90, "deadline_s": 900,
                       "similarity_threshold": 0.72, "max_concurrent": 2}}
    rules["batch"].update(batch)
    return rules


class PrivacyEnvCase(unittest.TestCase):
    """每个用例独立的临时 preferences 文件 + 临时 SQLite 库。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "dossier.db"
        self.prefs_path = Path(self._tmp.name) / "privacy_preferences.json"
        self._old_env = privacy.os.environ.get(ENV_NAME)
        privacy.os.environ[ENV_NAME] = str(self.prefs_path)
        privacy.invalidate_preferences_cache()
        self.addCleanup(self._restore_env)

    def _restore_env(self) -> None:
        if self._old_env is None:
            privacy.os.environ.pop(ENV_NAME, None)
        else:
            privacy.os.environ[ENV_NAME] = self._old_env
        privacy.invalidate_preferences_cache()

    def write_prefs(self, **kwargs) -> None:
        """等价于 PUT /api/privacy/preferences：原子写文件并让缓存失效。"""
        privacy.save_preferences(_prefs(**kwargs))

    def set_expiry(self, store, table: str, column: str, when: str, where: str = "1=1") -> None:
        with store._lock, store._conn:
            store._conn.execute(
                f'UPDATE "{table}" SET "{column}"=? WHERE {where}', (when,))

    def bumps(self):
        """记录全局用量计数，用例结束恢复（避免污染其它测试的断言）。"""
        from mylocalai.llm import llm_client
        llm_client.reset_usage()
        self.addCleanup(llm_client.reset_usage)


# ---------------------------------------------------------------------------
# BUG-01：批次文本/URL 正文/默认标题按 raw-input 策略落库
# ---------------------------------------------------------------------------

class BatchRawInputPolicyTests(PrivacyEnvCase):
    MATERIAL_A = "合成材料甲：某地自来水被下毒的私密原文"
    MATERIAL_B = "合成材料乙：另一条不应落库的私密原文"

    def _stores(self):
        from mylocalai.dossier.batches import BatchStore
        from mylocalai.dossier.service import DossierService
        from mylocalai.dossier.store import DossierStore
        from mylocalai.assistant.session_store import SessionStore

        store = BatchStore(self.db)                      # 未注入 → 现取偏好（N3）
        self.addCleanup(store.close)
        dossiers = DossierService(DossierStore(self.db))  # 同上
        self.addCleanup(dossiers.close)
        sessions = SessionStore(self.db)
        self.addCleanup(sessions.close)
        return store, dossiers, sessions

    def _items(self, store, bid):
        return {it["position"]: it for it in store.items(bid)}

    def test_raw_off_stores_no_text_and_runtime_items_are_used(self):
        from mylocalai.assistant.tools_batch import run_batch
        self.write_prefs(results=True, raw=False)
        store, dossiers, _sessions = self._stores()
        bid = store.create_batch("批次", "text",
                                 [{"text": self.MATERIAL_A}, {"text": self.MATERIAL_B}])
        items = self._items(store, bid)
        self.assertEqual([items[pos]["raw_text"] for pos in (0, 1)], ["", ""])
        self.assertIsNone(items[0]["raw_input_expires_at"])

        seen = []

        def verify(text, deep=False, on_component_done=None, cancel_check=None):
            seen.append(text)
            return {"label": "疑似谣言", "risk_score": 60.0,
                    "evidence_book": {"claim": text, "entries": []}}

        out = run_batch(
            bid, store=store, dossiers=dossiers, services={"verify": verify},
            rules=_rules(),
            items=[{"position": 0, "text": self.MATERIAL_A, "url": ""},
                   {"position": 1, "text": self.MATERIAL_B, "url": ""}])
        self.assertEqual(out["summary"]["ok"], 2)
        # 运行期确实在内存里拿到了原文（没有因为不落库而丢分析）
        self.assertEqual(seen, [self.MATERIAL_A, self.MATERIAL_B])
        # 处理完仍不落库、详情/历史读到的只有空 raw_text
        after = self._items(store, bid)
        self.assertEqual([after[pos]["raw_text"] for pos in (0, 1)], ["", ""])
        # 批次原标题/汇总 JSON 里也不出现材料摘要（同源组的 representative 也不落库）
        batch_row = store.get_batch(bid)
        self.assertNotIn("自来水", json.dumps(batch_row, ensure_ascii=False))
        self.assertNotIn(self.MATERIAL_A, json.dumps(batch_row, ensure_ascii=False))
        # 每条材料自动建的档案：默认标题/正文都不含材料摘要
        for it in after.values():
            dossier = dossiers.store.get_dossier(int(it["dossier_id"]))
            self.assertEqual(dossier["input_text"], "")
            self.assertNotIn("自来水", dossier["title"])
            self.assertEqual(dossier["title"], "未命名核查")
            self.assertNotIn("私密原文", json.dumps(dossier, ensure_ascii=False))

    def test_raw_off_url_body_not_stored_but_analyzed(self):
        from mylocalai.assistant.tools_batch import run_batch
        self.write_prefs(results=True, raw=False, external=True,
                         providers=["public-web"])
        store, dossiers, _ = self._stores()
        bid = store.create_batch("URL 批次", "urls",
                                 [{"text": "", "url": "https://example.com/a"}])
        seen = []

        def verify(text, deep=False, on_component_done=None, cancel_check=None):
            seen.append(text)
            return {"label": "存疑", "risk_score": 30.0,
                    "evidence_book": {"claim": text, "entries": []}}

        with mock.patch("mylocalai.retrieval.search.fetch_article",
                        return_value={"text": "抓取正文：私密网页内容"}):
            out = run_batch(bid, store=store, dossiers=dossiers,
                            services={"verify": verify}, rules=_rules())
        self.assertEqual(out["summary"]["ok"], 1)
        self.assertEqual(seen, ["抓取正文：私密网页内容"])
        items = self._items(store, bid)
        self.assertEqual(items[0]["raw_text"], "")
        self.assertIsNone(items[0]["raw_input_expires_at"])

    def test_raw_on_stores_text_with_expiry_and_purge_is_idempotent(self):
        from mylocalai.assistant.tools_batch import run_batch
        self.write_prefs(results=True, raw=True,
                         retention={"raw_input": 30})
        store, dossiers, _ = self._stores()
        bid = store.create_batch("批次", "text",
                                 [{"text": self.MATERIAL_A}, {"text": self.MATERIAL_B}])

        def verify(text, deep=False, on_component_done=None, cancel_check=None):
            return {"label": "疑似谣言", "risk_score": 60.0,
                    "evidence_book": {"claim": text, "entries": []}}

        run_batch(bid, store=store, dossiers=dossiers, services={"verify": verify},
                  rules=_rules())
        items = self._items(store, bid)
        self.assertEqual(items[0]["raw_text"], self.MATERIAL_A)
        self.assertTrue(items[0]["raw_input_expires_at"])

        # 到期清理：只清到期行、幂等；批次原文被擦除
        self.set_expiry(store, "batch_items", "raw_input_expires_at", PAST)
        self.set_expiry(store, "batch_items", "raw_input_expires_at", FUTURE,
                        where="position = 1")
        from mylocalai.dossier.store import DossierStore
        dstore = DossierStore(self.db)
        self.addCleanup(dstore.close)
        stats = dstore.purge_expired(now=NOW)
        self.assertEqual(stats["batch_input_rows_cleared"], 1)
        items = self._items(store, bid)
        self.assertEqual(items[0]["raw_text"], "")            # 到期行被擦除
        self.assertIsNone(items[0]["raw_input_expires_at"])
        self.assertEqual(items[1]["raw_text"], self.MATERIAL_B)  # 未到期不动
        self.assertEqual(dstore.purge_expired(now=NOW)["batch_input_rows_cleared"], 0)

    def test_raw_on_url_body_stored_with_expiry(self):
        from mylocalai.assistant.tools_batch import run_batch
        self.write_prefs(results=True, raw=True, external=True,
                         providers=["public-web"])
        store, dossiers, _ = self._stores()
        bid = store.create_batch("URL 批次", "urls",
                                 [{"text": "", "url": "https://example.com/a"}])

        def verify(text, deep=False, on_component_done=None, cancel_check=None):
            return {"label": "存疑", "risk_score": 30.0,
                    "evidence_book": {"claim": text, "entries": []}}

        with mock.patch("mylocalai.retrieval.search.fetch_article",
                        return_value={"text": "抓取正文"}):
            run_batch(bid, store=store, dossiers=dossiers,
                      services={"verify": verify}, rules=_rules())
        item = self._items(store, bid)[0]
        self.assertEqual(item["raw_text"], "抓取正文")
        self.assertTrue(item["raw_input_expires_at"])

    def test_batch_detail_api_never_exposes_hidden_text(self):
        try:
            from fastapi.testclient import TestClient
            import app as webapp
        except Exception as exc:  # noqa: BLE001  fastapi 缺失整组跳过
            self.skipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        from mylocalai.dossier.batches import BatchStore
        from mylocalai.dossier.profiles import ProfileStore
        from mylocalai.web import batch_api, profiles_api

        self.write_prefs(results=True, raw=False)
        store = BatchStore(self.db)
        self.addCleanup(store.close)
        profiles = ProfileStore(self.db)
        self.addCleanup(profiles.close)
        bid = store.create_batch("批次", "text", [{"text": "详情不应出现的私密材料"}])
        patches = [
            mock.patch.object(batch_api, "get_batch_store", lambda: store),
            mock.patch.object(profiles_api, "get_profile_store", lambda: profiles),
            mock.patch.object(webapp, "get_dossier_service", lambda: None),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        client = TestClient(webapp.app)
        resp = client.get(f"/api/batch/{bid}")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("详情不应出现的私密材料", resp.text)
        self.assertEqual(resp.json()["items"][0]["raw_text"], "")
        listed = client.get("/api/batch")
        self.assertNotIn("详情不应出现的私密材料", listed.text)


# ---------------------------------------------------------------------------
# BUG-02 / 05 / 27：订阅证据服从 external-cache；主题 claim_excerpt 是短元数据
# ---------------------------------------------------------------------------

class SubscriptionEvidencePrivacyTests(PrivacyEnvCase):
    def _setup(self, results=True, raw=True, cache=True):
        from mylocalai.assistant.tools_monitor import run_subscription
        from mylocalai.dossier.service import DossierService
        from mylocalai.dossier.store import DossierStore
        from mylocalai.dossier.subscriptions import SubscriptionStore

        self.write_prefs(results=results, raw=raw, cache=cache, external=True,
                         providers=["public-search"])
        self.sub_store = SubscriptionStore(self.db)
        self.addCleanup(self.sub_store.close)
        self.dossiers = DossierService(DossierStore(self.db))   # 未注入 → 现取（N3）
        self.addCleanup(self.dossiers.close)
        self.run_subscription = run_subscription
        topic = "某地自来水"
        sub_id = self.sub_store.create_subscription(
            topic, ["下毒"], [], 3600,
            profile_id=self.sub_store.active_profile_id())
        self.topic = topic
        return sub_id

    @staticmethod
    def _payload():
        return {"query": "q", "results": [
            {"url": "https://gov.cn/a", "title": "标题A", "snippet": "外部缓存正文片段",
             "domain": "gov.cn", "domain_tier": "官方", "source_kind": "官方",
             "stance": "反驳", "date": None},
            {"url": "https://news.example/b", "title": "标题B", "snippet": "另一个片段",
             "domain": "news.example", "domain_tier": "门户", "source_kind": "非官方",
             "stance": "无关", "date": None}],
            "engines": {"360": {"ok": True, "count": 2}}}

    def test_external_cache_off_stores_empty_snippet_keeps_short_metadata(self):
        sub_id = self._setup(results=True, raw=False, cache=False)
        sub = self.sub_store.get_subscription(sub_id)
        with mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=self._payload()):
            out = self.run_subscription(self.sub_store, sub, self.dossiers)
        self.assertEqual(out["status"], "ok")
        dossier = self.dossiers.store.get_dossier(
            self.sub_store.get_subscription(sub_id)["dossier_id"])
        # 原文本体（input_text）不落；主题 claim_excerpt 作为短元数据保留
        self.assertEqual(dossier["input_text"], "")
        self.assertEqual(dossier["claim_excerpt"], self.topic[:120])
        self.assertLessEqual(len(dossier["claim_excerpt"]), 120)
        evidence = self.dossiers.store.evidence(int(dossier["id"]))
        self.assertEqual(len(evidence), 2)
        for row in evidence:
            self.assertEqual(row["snippet"], "")       # 关闭缓存 → 不落正文
            self.assertIsNone(row["cache_expires_at"])
            self.assertTrue(row["url"])                # 必要短元数据仍保留

    def test_external_cache_on_snippet_has_expiry_and_purges_idempotently(self):
        sub_id = self._setup(results=True, raw=True, cache=True)
        sub = self.sub_store.get_subscription(sub_id)
        with mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=self._payload()):
            self.run_subscription(self.sub_store, sub, self.dossiers)
        dossier_id = int(self.sub_store.get_subscription(sub_id)["dossier_id"])
        evidence = self.dossiers.store.evidence(dossier_id)
        self.assertEqual(evidence[0]["snippet"], "外部缓存正文片段")
        self.assertTrue(evidence[0]["cache_expires_at"])
        self.set_expiry(self.dossiers.store, "evidence_entries", "cache_expires_at", PAST)
        stats = self.dossiers.store.purge_expired(now=NOW)
        self.assertEqual(stats["cache_rows_cleared"], 2)
        self.assertTrue(all(row["snippet"] == ""
                            for row in self.dossiers.store.evidence(dossier_id)))
        self.assertEqual(self.dossiers.store.purge_expired(now=NOW)["cache_rows_cleared"], 0)

    def test_topic_metadata_is_short_not_full_body(self):
        """BUG-05/27：主题 claim_excerpt/title 是短元数据，不是原文正文。"""
        sub_id = self._setup(results=True, raw=False, cache=False)
        sub = self.sub_store.get_subscription(sub_id)
        with mock.patch("mylocalai.retrieval.search.search_all",
                        return_value=self._payload()):
            self.run_subscription(self.sub_store, sub, self.dossiers)
        dossier = self.dossiers.store.get_dossier(
            self.sub_store.get_subscription(sub_id)["dossier_id"])
        self.assertEqual(dossier["input_text"], "")
        self.assertEqual(dossier["claim_excerpt"], self.topic)
        self.assertEqual(dossier["title"], self.topic[:24])


# ---------------------------------------------------------------------------
# N3：偏好只在构造时读一次的修复（PUT 后下一笔写立即生效）
# ---------------------------------------------------------------------------

class PreferenceFreshnessTests(PrivacyEnvCase):
    def test_dossier_service_reads_live_preferences(self):
        from mylocalai.dossier.service import DossierService
        from mylocalai.dossier.store import DossierStore

        self.write_prefs(results=True, raw=False)
        svc = DossierService(DossierStore(self.db))          # 构造时 raw=false
        self.addCleanup(svc.close)
        did_hidden = svc.start_dossier("私密原文：不对，这条不该落库")
        self.assertEqual(svc.store.get_dossier(did_hidden)["input_text"], "")

        self.write_prefs(results=True, raw=True)             # 等价 PUT
        did_saved = svc.start_dossier("第二次写入的原文")
        row = svc.store.get_dossier(did_saved)
        self.assertEqual(row["input_text"], "第二次写入的原文")
        self.assertTrue(row["raw_input_expires_at"])

        self.write_prefs(results=False, raw=True)            # 结果开关关闭
        self.assertIsNone(svc.start_dossier("第三条"))

    def test_session_store_reads_live_preferences(self):
        from mylocalai.assistant.session_store import SessionStore

        self.write_prefs(results=True, raw=False)
        sessions = SessionStore(self.db)                     # 构造时 raw=false
        self.addCleanup(sessions.close)
        sid = sessions.create_session("不应落库的标题")
        self.assertEqual(sessions.get_session(sid)["title"], "")
        sessions.add_message(sid, "user", "不应落库的用户原文")
        self.assertEqual(sessions.messages(sid)[0]["content"], "")

        self.write_prefs(results=True, raw=True)             # 等价 PUT
        sid2 = sessions.create_session("保存后的标题")
        self.assertEqual(sessions.get_session(sid2)["title"], "保存后的标题")
        self.assertTrue(sessions.get_session(sid2)["raw_input_expires_at"])
        sessions.add_message(sid2, "user", "保存后的原文")
        self.assertEqual(sessions.messages(sid2)[0]["content"], "保存后的原文")
        self.assertTrue(sessions.messages(sid2)[0]["raw_input_expires_at"])

    def test_batch_store_reads_live_preferences(self):
        from mylocalai.dossier.batches import BatchStore

        self.write_prefs(results=True, raw=False)
        store = BatchStore(self.db)
        self.addCleanup(store.close)
        bid = store.create_batch("批次", "text", [{"text": "隐藏正文"}])
        self.assertEqual(store.items(bid)[0]["raw_text"], "")
        self.write_prefs(results=True, raw=True)
        bid2 = store.create_batch("批次2", "text", [{"text": "保存正文"}])
        self.assertEqual(store.items(bid2)[0]["raw_text"], "保存正文")
        self.assertTrue(store.items(bid2)[0]["raw_input_expires_at"])

    def test_privacy_put_takes_effect_on_next_write_without_restart(self):
        try:
            from fastapi.testclient import TestClient
            import app as webapp
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        from mylocalai.assistant.session_store import SessionStore

        self.write_prefs(results=True, raw=False)
        sessions = SessionStore(self.db)      # 长生命周期单例：PUT 之前就存在
        self.addCleanup(sessions.close)
        client = TestClient(webapp.app)
        body = {
            "save_enabled": {"results": True, "raw_input": True, "external_cache": True},
            "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
            "external_processing_enabled": False,
            "external_processing_providers": [],
        }
        resp = client.put("/api/privacy/preferences", json=body)
        self.assertEqual(resp.status_code, 200, resp.text)
        sid = sessions.create_session("PUT 后写入的标题")
        self.assertEqual(sessions.get_session(sid)["title"], "PUT 后写入的标题")

    def test_put_preferences_never_deletes_history(self):
        try:
            from fastapi.testclient import TestClient
            import app as webapp
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        from mylocalai.assistant.session_store import SessionStore
        from mylocalai.dossier.store import DossierStore

        self.write_prefs(results=True, raw=True)
        sessions = SessionStore(self.db)
        self.addCleanup(sessions.close)
        store = DossierStore(self.db)
        self.addCleanup(store.close)
        sid = sessions.create_session("历史会话标题")
        sessions.add_message(sid, "user", "历史用户原文")
        did = store.create_dossier("历史档案", "历史档案原文")
        client = TestClient(webapp.app)
        resp = client.put("/api/privacy/preferences", json={
            "save_enabled": {"results": False, "raw_input": False,
                             "external_cache": False},
            "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
            "external_processing_enabled": False,
            "external_processing_providers": [],
        })
        self.assertEqual(resp.status_code, 200, resp.text)
        # PUT 只改后续写入策略：历史行原样保留
        self.assertEqual(sessions.get_session(sid)["title"], "历史会话标题")
        self.assertEqual(sessions.messages(sid)[0]["content"], "历史用户原文")
        self.assertEqual(store.get_dossier(did)["input_text"], "历史档案原文")


# ---------------------------------------------------------------------------
# 隐私清理 API（契约第 3 节）
# ---------------------------------------------------------------------------

class CleanupApiTests(PrivacyEnvCase):
    def setUp(self) -> None:
        super().setUp()
        from mylocalai.assistant.session_store import SessionStore
        from mylocalai.dossier.batches import BatchStore
        from mylocalai.dossier.store import DossierStore
        from mylocalai.web import privacy_api

        self.write_prefs(results=True, raw=True, cache=True)
        self.store = DossierStore(self.db)
        self.addCleanup(self.store.close)
        self.batches = BatchStore(self.db, privacy=_privacy())
        self.addCleanup(self.batches.close)
        self.sessions = SessionStore(self.db, privacy=_privacy())
        self.addCleanup(self.sessions.close)
        self._seed()
        patcher = mock.patch.object(privacy_api, "get_cleanup_store", lambda: self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        try:
            from fastapi.testclient import TestClient
            import app as webapp
        except Exception as exc:  # noqa: BLE001
            self.skipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        self.client = TestClient(webapp.app)

    def _seed(self) -> None:
        # raw_input：到期 1 行 + 未到期 1 行（dossiers）
        self.did_raw = self.store.create_dossier(
            "raw", "RAW-DOSSIER-SECRET", save_result=False, save_raw_input=True,
            raw_input_retention_days=1)
        self.did_keep = self.store.create_dossier(
            "keep", "KEEP-DOSSIER-SECRET", save_result=False, save_raw_input=True,
            raw_input_retention_days=1)
        # results：到期档案整行删除
        self.did_result = self.store.create_dossier(
            "result", "", save_result=True, result_retention_days=1,
            save_raw_input=False)
        # external_cache：到期 1 行 + 未到期 1 行
        self.store.add_evidence(self.did_raw, 1, [{
            "url": "https://e/1", "snippet": "CACHE-SECRET", "fetched_at": PAST}],
            save_external_cache=True, cache_retention_days=1)
        self.store.add_evidence(self.did_keep, 1, [{
            "url": "https://e/2", "snippet": "CACHE-KEEP", "fetched_at": PAST}],
            save_external_cache=True, cache_retention_days=1)
        # 批次原文：到期 1 条 + 未到期 1 条
        self.bid_raw = self.batches.create_batch(
            "batch", "text", [{"text": "BATCH-SECRET"}], persist_raw=True)
        self.bid_keep = self.batches.create_batch(
            "batch2", "text", [{"text": "BATCH-KEEP"}], persist_raw=True)
        # 会话/消息/工具参数：到期 1 行 + 未到期 1 行
        self.sid_raw = self.sessions.create_session("SESSION-TITLE-SECRET")
        user_mid = self.sessions.add_message(self.sid_raw, "user", "MESSAGE-SECRET")
        result_mid = self.sessions.add_message(self.sid_raw, "assistant",
                                               "RESULT-MESSAGE-SECRET")
        self.sid_keep = self.sessions.create_session("SESSION-KEEP")
        self.sessions.add_message(self.sid_keep, "user", "MESSAGE-KEEP")
        run_id = self.sessions.start_run(self.sid_raw, "tool", {"text": "ARGS-SECRET"})
        self.sessions.finish_run(run_id, "ok")
        # 把 target 行改成"已到期"，keep 行改成"很远未来"
        self.set_expiry(self.store, "dossiers", "raw_input_expires_at", PAST,
                        where=f"id = {self.did_raw}")
        self.set_expiry(self.store, "dossiers", "raw_input_expires_at", FUTURE,
                        where=f"id = {self.did_keep}")
        self.set_expiry(self.store, "dossiers", "result_expires_at", PAST,
                        where=f"id = {self.did_result}")
        self.set_expiry(self.store, "sessions", "raw_input_expires_at", PAST,
                        where=f"id = {self.sid_raw}")
        self.set_expiry(self.store, "sessions", "raw_input_expires_at", FUTURE,
                        where=f"id = {self.sid_keep}")
        self.set_expiry(self.store, "messages", "raw_input_expires_at", PAST,
                        where=f"id = {user_mid}")
        self.set_expiry(self.store, "messages", "result_expires_at", PAST,
                        where=f"id = {result_mid}")
        self.set_expiry(self.store, "tool_runs", "input_expires_at", PAST)
        self.set_expiry(self.store, "evidence_entries", "cache_expires_at", PAST,
                        where="url = 'https://e/1'")
        self.set_expiry(self.store, "evidence_entries", "cache_expires_at", FUTURE,
                        where="url = 'https://e/2'")
        self.set_expiry(self.batches, "batch_items", "raw_input_expires_at", PAST,
                        where=f"batch_id = {self.bid_raw}")
        self.set_expiry(self.batches, "batch_items", "raw_input_expires_at", FUTURE,
                        where=f"batch_id = {self.bid_keep}")

    def _preview(self) -> dict:
        resp = self.client.get("/api/privacy/cleanup/preview")
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def _tables(self, payload: dict) -> dict:
        # 同一 (table, column) 可能出现在多个类别（messages.content / tool_runs.args）
        return {(row["table"], row["column"], row["category"]): row
                for row in payload["tables"]}

    def test_preview_counts_and_does_not_modify(self):
        payload = self._preview()
        self.assertTrue(payload["dry_run"])
        self.assertIn("as_of", payload)
        tables = self._tables(payload)
        expected = {
            ("dossiers", "result", "results"),
            ("dossiers", "input_text", "raw_input"),
            ("sessions", "title", "raw_input"),
            ("messages", "content", "raw_input"),
            ("tool_runs", "args", "raw_input"),
            ("batch_items", "raw_text", "raw_input"),
            ("evidence_entries", "snippet", "external_cache"),
            ("messages", "content", "results"),
            ("tool_runs", "args", "results"),
        }
        for key in expected:
            self.assertIn(key, tables)
        self.assertEqual(tables[("batch_items", "raw_text", "raw_input")]["expired_rows"], 1)
        self.assertEqual(tables[("batch_items", "raw_text", "raw_input")]["total_rows"], 2)
        self.assertEqual(
            tables[("evidence_entries", "snippet", "external_cache")]["expired_rows"], 1)
        for category in ("raw_input", "external_cache", "results"):
            self.assertGreaterEqual(payload["totals"][category], 1)
        # 预览不改数据
        self.assertEqual(self.store.get_dossier(self.did_raw)["input_text"],
                         "RAW-DOSSIER-SECRET")
        self.assertEqual(self.batches.items(self.bid_raw)[0]["raw_text"],
                         "BATCH-SECRET")
        self.assertEqual(self.store.evidence(self.did_raw)[0]["snippet"], "CACHE-SECRET")
        self.assertIsNotNone(self.store.get_dossier(self.did_result))

    def test_execute_raw_input_only_is_idempotent_and_category_isolated(self):
        resp = self.client.post("/api/privacy/cleanup", json={
            "categories": ["raw_input"]})
        self.assertEqual(resp.status_code, 200, resp.text)
        payload = resp.json()
        self.assertFalse(payload["dry_run"])
        self.assertGreaterEqual(payload["removed"].get("batch_items", 0), 1)
        self.assertGreaterEqual(payload["removed"].get("dossiers", 0), 1)
        # raw_input 到期行被清、未到期行不动
        self.assertEqual(self.store.get_dossier(self.did_raw)["input_text"], "")
        self.assertEqual(self.store.get_dossier(self.did_keep)["input_text"],
                         "KEEP-DOSSIER-SECRET")
        self.assertEqual(self.sessions.get_session(self.sid_raw)["title"], "")
        self.assertEqual(self.sessions.get_session(self.sid_keep)["title"], "SESSION-KEEP")
        self.assertEqual(self.batches.items(self.bid_raw)[0]["raw_text"], "")
        self.assertEqual(self.batches.items(self.bid_keep)[0]["raw_text"], "BATCH-KEEP")
        # 分类不串：results / external_cache 数据仍在
        self.assertIsNotNone(self.store.get_dossier(self.did_result))
        self.assertEqual(self.store.evidence(self.did_raw)[0]["snippet"], "CACHE-SECRET")

        again = self.client.post("/api/privacy/cleanup",
                                 json={"categories": ["raw_input"]}).json()
        self.assertEqual(sum(int(v) for v in again["removed"].values()), 0)
        self.assertTrue(all(value == 0 for value in again["totals"].values()))

    def test_execute_all_categories_clears_results_and_cache(self):
        payload = self.client.post("/api/privacy/cleanup", json={}).json()
        self.assertGreaterEqual(payload["removed"].get("dossiers", 0), 1)
        self.assertGreaterEqual(payload["removed"].get("evidence_entries", 0), 1)
        self.assertGreaterEqual(payload["removed"].get("batch_items", 0), 1)
        self.assertIsNone(self.store.get_dossier(self.did_result))     # 结果行级联删除
        evidence = {row["url"]: row for row in self.store.evidence(self.did_raw)}
        self.assertEqual(evidence["https://e/1"]["snippet"], "")
        self.assertEqual(evidence["https://e/1"]["url"], "https://e/1")
        self.assertEqual(self.batches.items(self.bid_raw)[0]["raw_text"], "")
        # 全部再跑一次：幂等全 0
        again = self.client.post("/api/privacy/cleanup", json={}).json()
        self.assertEqual(sum(int(v) for v in again["removed"].values()), 0)
        # 未到期数据一条不少
        self.assertEqual(self.store.get_dossier(self.did_keep)["input_text"],
                         "KEEP-DOSSIER-SECRET")
        keep_evidence = [row for row in self.store.evidence(self.did_keep)
                         if row["snippet"] == "CACHE-KEEP"]
        self.assertEqual(len(keep_evidence), 1)

    def test_execute_dry_run_equals_preview_and_changes_nothing(self):
        resp = self.client.post("/api/privacy/cleanup",
                                json={"categories": None, "dry_run": True})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.json()["dry_run"])
        self.assertNotIn("removed", resp.json())
        self.assertEqual(self.batches.items(self.bid_raw)[0]["raw_text"], "BATCH-SECRET")

    def test_unknown_category_is_400(self):
        resp = self.client.post("/api/privacy/cleanup",
                                json={"categories": ["conversation"]})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("未知清理类别", resp.json()["detail"])

    def test_legacy_db_missing_table_or_column_is_skipped(self):
        import mylocalai.dossier.store as ds
        original_table = ds._table_exists
        original_column = ds._column_exists

        def no_batch_items(conn, table):
            return False if table == "batch_items" else original_table(conn, table)

        def no_cache_expiry(conn, table, column):
            if (table, column) == ("evidence_entries", "cache_expires_at"):
                return False
            return original_column(conn, table, column)

        with mock.patch.object(ds, "_table_exists", new=no_batch_items), \
                mock.patch.object(ds, "_column_exists", new=no_cache_expiry):
            preview = self.store.cleanup_preview()
            keys = {(row["table"], row["column"]) for row in preview["tables"]}
            self.assertNotIn(("batch_items", "raw_text"), keys)
            self.assertNotIn(("evidence_entries", "snippet"), keys)
            skipped = {(row["table"], row["column"]) for row in preview["skipped"]}
            self.assertIn(("batch_items", "raw_text"), skipped)
            self.assertIn(("evidence_entries", "snippet"), skipped)
            executed = self.store.cleanup_expired()
            self.assertNotIn("batch_items", executed["removed"])
            self.assertNotIn("evidence_entries", executed["removed"])
        # 恢复后仍可正常清理（旧库缺表缺列只跳过，不 500）
        self.assertEqual(self.store.cleanup_preview()["totals"]["raw_input"] > 0, True)

    def test_execute_only_honours_reference_time(self):
        """now 早于所有到期时间 → 一行不清（只清已到期）。"""
        preview = self.store.cleanup_preview(now="1990-01-01T00:00:00+00:00")
        self.assertTrue(all(value == 0 for value in preview["totals"].values()))
        result = self.store.cleanup_expired(now="1990-01-01T00:00:00+00:00")
        self.assertEqual(sum(int(v) for v in result["removed"].values()), 0)
        self.assertEqual(self.batches.items(self.bid_raw)[0]["raw_text"], "BATCH-SECRET")

    def test_categories_match_privacy_data_categories(self):
        import mylocalai.dossier.store as ds
        self.assertEqual(set(ds._CLEANUP_CATEGORIES), set(DATA_CATEGORIES))


# ---------------------------------------------------------------------------
# 成本存储（契约第 4 节）
# ---------------------------------------------------------------------------

class CostStorageTests(PrivacyEnvCase):
    def setUp(self) -> None:
        super().setUp()
        self.bumps()

    def test_turn_cost_roundtrip_and_upsert(self):
        from mylocalai.assistant.session_store import SessionStore

        store = SessionStore(self.db, privacy=_privacy())
        self.addCleanup(store.close)
        sid = store.create_session("成本会话")
        store.record_turn_cost(sid, "turn-1", {
            "route": {"requests": 1, "tokens": 100},
            "tool": {"requests": 2, "tokens": 50},
        }, complete=True)
        store.record_turn_cost(sid, "turn-2", {
            "summary": {"requests": 1, "tokens": 20},
        }, complete=False)
        cost = store.session_cost(sid)
        self.assertEqual(cost["requests"], 4)
        self.assertEqual(cost["tokens"], 170)
        self.assertFalse(cost["complete"])
        self.assertEqual([t["turn_id"] for t in cost["turns"]], ["turn-1", "turn-2"])
        self.assertEqual(cost["turns"][0]["segments"]["tool"]["tokens"], 50)
        self.assertFalse(cost["legacy"])

        # 幂等 upsert：同 turn_id 覆盖而不是新增行
        store.record_turn_cost(sid, "turn-1", {
            "route": {"requests": 1, "tokens": 200},
        }, complete=True)
        cost = store.session_cost(sid)
        self.assertEqual(len(cost["turns"]), 2)
        self.assertEqual(cost["tokens"], 220)
        self.assertEqual(cost["turns"][0]["tokens"], 200)

        # 新一轮补齐后 complete=True
        store.record_turn_cost(sid, "turn-2", {
            "summary": {"requests": 1, "tokens": 20},
        }, complete=True)
        self.assertTrue(store.session_cost(sid)["complete"])

    def test_legacy_data_is_marked_incomplete_without_fabricating(self):
        from mylocalai.assistant.session_store import SessionStore

        store = SessionStore(self.db, privacy=_privacy())
        self.addCleanup(store.close)
        sid = store.create_session("旧会话")
        run_id = store.start_run(sid, "verify_claim", {"text": "x"})
        store.finish_run(run_id, "ok", requests=5, tokens=500)
        cost = store.session_cost(sid)
        self.assertEqual((cost["requests"], cost["tokens"]), (0, 0))   # 不补造
        self.assertFalse(cost["complete"])
        self.assertTrue(cost["legacy"])
        self.assertEqual(cost["legacy_tool_runs"], {"requests": 5, "tokens": 500})
        self.assertEqual(cost["turns"], [])
        self.assertIn("旧口径", cost["legacy_note"])

    def test_unknown_session_returns_empty_complete_cost(self):
        from mylocalai.assistant.session_store import SessionStore

        store = SessionStore(self.db, privacy=_privacy())
        self.addCleanup(store.close)
        cost = store.session_cost(99999)
        self.assertEqual((cost["requests"], cost["tokens"]), (0, 0))
        self.assertTrue(cost["complete"])
        self.assertEqual(cost["turns"], [])

    def test_batch_item_costs_match_summary(self):
        """每条条目分析落 analysis_runs(requests/tokens)，summary 与条目之和可对拍。"""
        from mylocalai.assistant.tools_batch import run_batch
        from mylocalai.dossier.batches import BatchStore
        from mylocalai.dossier.service import DossierService
        from mylocalai.dossier.store import DossierStore
        from mylocalai.llm import llm_client

        self.write_prefs(results=True, raw=True)
        batches = BatchStore(self.db)
        self.addCleanup(batches.close)
        dossiers = DossierService(DossierStore(self.db))
        self.addCleanup(dossiers.close)
        run_store = DossierStore(self.db)
        self.addCleanup(run_store.close)
        bid = batches.create_batch("成本批次", "text",
                                   [{"text": "材料甲"}, {"text": "材料乙"}])

        def verify(text, deep=False, on_component_done=None, cancel_check=None):
            llm_client.record_usage(requests=1, tokens=100)
            llm_client.record_usage(requests=1, tokens=20)
            return {"label": "疑似谣言", "risk_score": 60.0,
                    "evidence_book": {"claim": text, "entries": []}}

        out = run_batch(bid, store=batches, dossiers=dossiers,
                        services={"verify": verify}, rules=_rules())
        summary = batches.get_batch(bid)["summary"]
        self.assertEqual(summary["cost_source"], "items")
        self.assertEqual(summary["cost"], {"requests": 4, "tokens": 240})
        per_item = []
        for item in batches.items(bid):
            runs = run_store.runs(int(item["dossier_id"]))
            self.assertEqual(len(runs), 1)
            per_item.append((runs[0]["requests"], runs[0]["tokens"]))
        self.assertEqual(per_item, [(2, 120), (2, 120)])
        self.assertEqual(sum(r for r, _t in per_item), summary["cost"]["requests"])
        self.assertEqual(sum(t for _r, t in per_item), summary["cost"]["tokens"])
        self.assertEqual(out["summary"]["cost"], summary["cost"])


class SchemaV14Tests(PrivacyEnvCase):
    def test_migration_adds_batch_expiry_column_and_turn_cost_table(self):
        from mylocalai.dossier.store import SCHEMA_VERSION, connect, migrate
        conn = connect(self.db)
        try:
            self.assertEqual(migrate(conn), SCHEMA_VERSION)
            self.assertEqual(migrate(conn), 0)
            batch_cols = {row["name"] for row in conn.execute(
                "PRAGMA table_info(batch_items)")}
            self.assertIn("raw_input_expires_at", batch_cols)
            tables = {row["name"] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("turn_costs", tables)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
