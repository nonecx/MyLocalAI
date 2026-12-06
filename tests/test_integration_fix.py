# -*- coding: utf-8 -*-
"""Lead 集成接线测试：保留策略周期维护（计划 0.3）+ 会话成本对外口径（计划 2.1）。

这两处是把并行代理交付的存储/成本原语接进 Web 应用层的"最后一段线"：
- `web.app.run_maintenance_once()` / lifespan 维护线程（到期数据幂等清理）；
- `/api/sessions` 与 `/api/sessions/{id}/messages` 的 cost 改为逐轮 turn_costs 汇总，
  旧库退回 tool_runs 旧口径并显式标 legacy/incomplete。

全部隔离：临时 SQLite + 临时 prefs + TestClient + mock，零真实配额、零真实网络。
"""

from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.core.privacy import PrivacyPreferences, _validated  # noqa: E402


def _prefs(*, results: bool = True, raw: bool = True) -> PrivacyPreferences:
    return PrivacyPreferences(_validated({
        "schema_version": 1,
        "save_enabled": {"results": results, "raw_input": raw,
                         "external_cache": False},
        "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
        "external_processing_enabled": False,
        "external_processing_providers": [],
    }))


class _TempDbCase(unittest.TestCase):
    """公共夹具：临时库 + 注入 get_session_store / get_dossier_service / 平台 store。"""

    def setUp(self) -> None:
        from mylocalai.assistant.session_store import SessionStore
        from mylocalai.dossier.service import DossierService
        from mylocalai.dossier.store import DossierStore
        import mylocalai.web.app as webapp

        self.webapp = webapp
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = Path(self.tmp.name) / "dossier.db"
        self.store = SessionStore(db)
        self.addCleanup(self.store.close)
        self.service = DossierService(DossierStore(db), privacy=_prefs())
        self.addCleanup(self.service.close)
        self.platform_store = mock.Mock()
        self.platform_store.purge_expired_feed.return_value = 0

        for target, attr, value in (
            (webapp, "get_session_store", lambda: self.store),
            (webapp, "get_dossier_service", lambda: self.service),
            ("mylocalai.web.platform_api.get_store", None, lambda: self.platform_store),
        ):
            if attr is None:
                patcher = mock.patch(target, value)
            else:
                patcher = mock.patch.object(target, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)


class MaintenanceTests(_TempDbCase):
    def test_maintenance_purges_expired_raw_input_idempotently(self):
        """到期 raw-input 被清掉，第二次运行全 0（幂等），且不碰未到期数据。"""
        did = self.service.start_dossier("到期材料正文", "到期材料标题")
        self.assertIsNotNone(did)
        keep = self.service.start_dossier("未到期正文", "未到期标题")
        self.assertIsNotNone(keep)
        with self.service.store._lock, self.service.store._conn:
            self.service.store._conn.execute(
                "UPDATE dossiers SET raw_input_expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", did))

        first = self.webapp.run_maintenance_once(now="2026-12-06T00:00:00+00:00")
        self.assertEqual(first["errors"], [])
        self.assertGreaterEqual(first["dossier"]["input_rows_cleared"], 1)
        self.assertEqual(self.service.store.get_dossier(did)["input_text"], "")
        # 未到期数据保持不动
        self.assertEqual(self.service.store.get_dossier(keep)["input_text"], "未到期正文")

        second = self.webapp.run_maintenance_once(now="2026-12-06T00:00:00+00:00")
        self.assertEqual(second["dossier"]["input_rows_cleared"], 0)
        self.assertEqual(self.platform_store.purge_expired_feed.call_count, 2)

    def test_maintenance_failure_is_reported_not_raised(self):
        with mock.patch.object(self.webapp, "get_dossier_service",
                               side_effect=RuntimeError("档案库不可读")):
            result = self.webapp.run_maintenance_once()
        self.assertTrue(result["errors"])
        self.assertIn("RuntimeError", result["errors"][0])

    def test_maintenance_interval_env_parsing(self):
        default = self.webapp._MAINTENANCE_DEFAULT_INTERVAL_S
        with mock.patch.dict(os.environ, {"MYLOCALAI_MAINTENANCE_INTERVAL_S": "120"}):
            self.assertEqual(self.webapp._maintenance_interval(), 120.0)
        with mock.patch.dict(os.environ, {"MYLOCALAI_MAINTENANCE_INTERVAL_S": "bad"}):
            self.assertEqual(self.webapp._maintenance_interval(), default)
        with mock.patch.dict(os.environ, {"MYLOCALAI_MAINTENANCE_INTERVAL_S": "-5"}):
            self.assertEqual(self.webapp._maintenance_interval(), default)

    def test_lifespan_starts_and_stops_maintenance_in_single_worker(self):
        stop = mock.Mock()
        with mock.patch.object(self.webapp, "_WORKERS", 1), \
             mock.patch.object(self.webapp, "_start_maintenance_thread",
                               return_value=(mock.Mock(), stop)) as start, \
             mock.patch("mylocalai.web.monitor_api.start_scheduler"), \
             mock.patch("mylocalai.web.monitor_api.stop_scheduler"), \
             mock.patch("mylocalai.web.platform_api.start_scheduler_if_enabled",
                        return_value=False):
            async def exercise():
                async with self.webapp._lifespan(self.webapp.app):
                    pass
            asyncio.run(exercise())
        start.assert_called_once_with()
        stop.set.assert_called_once_with()

    def test_lifespan_multiworker_skips_maintenance(self):
        with mock.patch.object(self.webapp, "_WORKERS", 2), \
             mock.patch.object(self.webapp, "_start_maintenance_thread") as start, \
             mock.patch("mylocalai.web.monitor_api.start_scheduler"), \
             mock.patch("mylocalai.web.monitor_api.stop_scheduler"):
            async def exercise():
                async with self.webapp._lifespan(self.webapp.app):
                    pass
            asyncio.run(exercise())
        start.assert_not_called()


class SessionCostApiTests(_TempDbCase):
    def setUp(self) -> None:
        super().setUp()
        try:
            from fastapi.testclient import TestClient
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"fastapi 缺失: {type(exc).__name__}: {exc}")
        self.client = TestClient(self.webapp.app)

    def test_turn_costs_surface_in_session_api(self):
        sid = self.store.create_session("逐轮成本会话")
        self.store.record_turn_cost(
            sid, "t1",
            {"route": {"requests": 1, "tokens": 40},
             "tool": {"requests": 1, "tokens": 60}},
            complete=True)
        data = self.client.get(f"/api/sessions/{sid}/messages").json()
        cost = data["cost"]
        self.assertEqual((cost["requests"], cost["tokens"]), (2, 100))
        self.assertTrue(cost["complete"])
        self.assertFalse(cost["legacy"])
        self.assertEqual(len(cost["turns"]), 1)
        self.assertEqual(cost["turns"][0]["turn_id"], "t1")
        self.assertEqual(cost["turns"][0]["segments"]["tool"]["tokens"], 60)

        listing = self.client.get("/api/sessions").json()["sessions"]
        item = next(s for s in listing if s["id"] == sid)
        self.assertEqual((item["cost"]["requests"], item["cost"]["tokens"]), (2, 100))
        self.assertTrue(item["cost"]["complete"])

    def test_turn_cost_upsert_keeps_single_row(self):
        sid = self.store.create_session("重复轮成本")
        self.store.record_turn_cost(sid, "t1", {"route": {"requests": 1, "tokens": 10}})
        self.store.record_turn_cost(sid, "t1", {"route": {"requests": 1, "tokens": 25}})
        data = self.client.get(f"/api/sessions/{sid}/messages").json()
        cost = data["cost"]
        self.assertEqual(len(cost["turns"]), 1)
        self.assertEqual((cost["requests"], cost["tokens"]), (1, 25))

    def test_incomplete_turn_is_flagged(self):
        sid = self.store.create_session("计量盲区会话")
        self.store.record_turn_cost(sid, "t1", {"route": {"requests": 1, "tokens": 10}},
                                    complete=False)
        cost = self.client.get(f"/api/sessions/{sid}/messages").json()["cost"]
        self.assertFalse(cost["complete"])
        self.assertFalse(cost["legacy"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
