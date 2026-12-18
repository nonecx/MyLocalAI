# -*- coding: utf-8 -*-
"""W5 · 信息流时间/存量/结论字段专项测试（DB v15）。

关注点（对外可观察语义）：
  - 新库 v15 列齐、默认值正确；v14 存量库升级只补 v15 一段，旧行按契约回填：
    published_at=discovered_at、first_seen_at=created_at、last_seen_at=created_at；
    原文发布时间未知（discovered_at 为空）就保持空，不能拿入库时间冒充；
  - 迁移幂等：重复 migrate 返回 0、回填值不再变；账本丢失但列已在场时只补账，
    带空值守卫的回填不覆盖已写入的新值；
  - add_feed_entry 时间链：published_at 缺省回退 discovered_at；first_seen_at
    缺省用入库时刻（与 created_at 同一时刻）；last_seen_at 缺省回退 first_seen_at；
  - 跨轮重复命中：add 仍返回 None（URL 唯一去重闸不变），touch_feed_entry 按原始
    url 命中并只推进 last_seen_at / seen_count / last_scan_id；
  - latest_e_record_for_query 返回 {e_score, entry_id, created_at, scan_id}，
    取"最近一条 e_score 非空"，供 runner 写 baseline_* 与 growth。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.dossier.store import (MIGRATIONS, SCHEMA_VERSION,  # noqa: E402
                                      connect, migrate)
from mylocalai.platform.store import PlatformStore  # noqa: E402

V15_COLUMNS = ("published_at", "first_seen_at", "last_seen_at", "seen_count",
               "last_scan_id", "deep_trigger", "verdict_confidence",
               "has_factual_claim", "verdict_basis", "marker_points")


class TestV15SchemaAndBackfill(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.db = Path(self.tmp.name) / "dossier.db"

    def tearDown(self):
        self.tmp.cleanup()

    def _to_v14(self, conn):
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                            version    INTEGER PRIMARY KEY,
                            applied_at TEXT NOT NULL)""")
        for i, script in enumerate(MIGRATIONS[:14], start=1):
            conn.executescript(script)
            conn.execute("INSERT INTO schema_migrations (version, applied_at)"
                         " VALUES (?, '2026-12-01T00:00:00+08:00')", (i,))
        conn.commit()

    def test_fresh_db_has_v15_columns_with_contract_defaults(self):
        conn = connect(self.db)
        try:
            self.assertEqual(SCHEMA_VERSION, 15)
            self.assertEqual(migrate(conn), SCHEMA_VERSION)
            info = {r["name"]: r for r in conn.execute("PRAGMA table_info(feed_entries)")}
            for name in V15_COLUMNS:
                self.assertIn(name, info)
            self.assertEqual((info["published_at"]["type"], info["published_at"]["notnull"],
                              info["published_at"]["dflt_value"]), ("TEXT", 1, "''"))
            self.assertEqual((info["first_seen_at"]["type"], info["first_seen_at"]["notnull"],
                              info["first_seen_at"]["dflt_value"]), ("TEXT", 1, "''"))
            self.assertEqual((info["last_seen_at"]["type"], info["last_seen_at"]["notnull"],
                              info["last_seen_at"]["dflt_value"]), ("TEXT", 1, "''"))
            self.assertEqual((info["seen_count"]["type"], info["seen_count"]["notnull"],
                              info["seen_count"]["dflt_value"]), ("INTEGER", 1, "1"))
            self.assertEqual((info["last_scan_id"]["type"], info["last_scan_id"]["notnull"]),
                             ("INTEGER", 0))
            self.assertEqual((info["deep_trigger"]["type"], info["deep_trigger"]["notnull"],
                              info["deep_trigger"]["dflt_value"]), ("TEXT", 1, "''"))
            self.assertEqual((info["verdict_confidence"]["type"],
                              info["verdict_confidence"]["notnull"],
                              info["verdict_confidence"]["dflt_value"]), ("TEXT", 1, "''"))
            self.assertEqual((info["has_factual_claim"]["type"],
                              info["has_factual_claim"]["notnull"]), ("INTEGER", 0))
            self.assertEqual((info["verdict_basis"]["type"], info["verdict_basis"]["notnull"],
                              info["verdict_basis"]["dflt_value"]), ("TEXT", 1, "''"))
            self.assertEqual((info["marker_points"]["type"], info["marker_points"]["notnull"],
                              info["marker_points"]["dflt_value"]), ("INTEGER", 1, "0"))
            # SQL 默认值：只给必填列插旧式行，新列按默认值落库
            with conn:
                qid = conn.execute(
                    "INSERT INTO watch_queries (query, created_at) VALUES ('q', 't')"
                ).lastrowid
                conn.execute(
                    "INSERT INTO feed_entries (query_id, title, url, created_at)"
                    " VALUES (?, 't', 'https://raw.invalid/1', 't')", (qid,))
            row = conn.execute("SELECT * FROM feed_entries WHERE url = 'https://raw.invalid/1'"
                               ).fetchone()
            self.assertEqual(row["published_at"], "")
            self.assertEqual(row["first_seen_at"], "")
            self.assertEqual(row["last_seen_at"], "")
            self.assertEqual(row["seen_count"], 1)
            self.assertIsNone(row["last_scan_id"])
            self.assertEqual(row["deep_trigger"], "")
            self.assertEqual(row["verdict_confidence"], "")
            self.assertIsNone(row["has_factual_claim"])
            self.assertEqual(row["verdict_basis"], "")
            self.assertEqual(row["marker_points"], 0)
            self.assertEqual(migrate(conn), 0)
        finally:
            conn.close()

    def test_v14_upgrade_backfills_only_once_and_is_idempotent(self):
        conn = connect(self.db)
        try:
            self._to_v14(conn)
            with conn:
                qid = conn.execute(
                    "INSERT INTO watch_queries (query, created_at) VALUES ('旧词', 't')"
                ).lastrowid
                conn.execute(
                    "INSERT INTO feed_entries (query_id, title, url, domain, e_score,"
                    " discovered_at, created_at) VALUES (?, '旧条目', 'https://old.invalid/1',"
                    " 'old.invalid', 33.0, '2026-11-01T08:00:00+08:00',"
                    " '2026-11-01T09:00:00+08:00')", (qid,))
                conn.execute(
                    "INSERT INTO feed_entries (query_id, title, url, discovered_at,"
                    " created_at) VALUES (?, '无发布时间', 'https://old.invalid/2', '',"
                    " '2026-11-02T09:00:00+08:00')", (qid,))
            self.assertEqual(migrate(conn), 1)
            self.assertEqual(migrate(conn), 0)
            self.assertEqual(migrate(conn), 0)
            one = conn.execute("SELECT * FROM feed_entries WHERE url = 'https://old.invalid/1'"
                               ).fetchone()
            self.assertEqual(one["published_at"], "2026-11-01T08:00:00+08:00")
            self.assertEqual(one["first_seen_at"], "2026-11-01T09:00:00+08:00")
            self.assertEqual(one["last_seen_at"], "2026-11-01T09:00:00+08:00")
            self.assertEqual(one["seen_count"], 1)
            self.assertIsNone(one["last_scan_id"])
            self.assertIsNone(one["has_factual_claim"])
            self.assertEqual(one["marker_points"], 0)
            self.assertEqual(one["e_score"], 33.0)                  # 旧列原样保留
            self.assertEqual(one["domain"], "old.invalid")
            two = conn.execute("SELECT * FROM feed_entries WHERE url = 'https://old.invalid/2'"
                               ).fetchone()
            self.assertEqual(two["published_at"], "")               # 未知不冒充
            self.assertEqual(two["first_seen_at"], "2026-11-02T09:00:00+08:00")
            self.assertEqual(two["last_seen_at"], "2026-11-02T09:00:00+08:00")
            # 升级后若有人把旧列改掉，再次 migrate 不得重新回填/覆盖
            with conn:
                conn.execute(
                    "UPDATE feed_entries SET discovered_at = '1999-01-01',"
                    " created_at = '1999-01-01' WHERE url = 'https://old.invalid/2'")
            self.assertEqual(migrate(conn), 0)
            two = conn.execute("SELECT * FROM feed_entries WHERE url = 'https://old.invalid/2'"
                               ).fetchone()
            self.assertEqual(two["published_at"], "")
            self.assertEqual(two["first_seen_at"], "2026-11-02T09:00:00+08:00")
            self.assertEqual(two["last_seen_at"], "2026-11-02T09:00:00+08:00")
        finally:
            conn.close()

    def test_replayed_backfill_does_not_clobber_new_values(self):
        """账本缺 v15 但列已在场：migrate 只补账；带空值守卫的回填保留新值，
        只把仍为空串的列从旧列补齐。"""
        conn = connect(self.db)
        try:
            self.assertEqual(migrate(conn), SCHEMA_VERSION)
            with conn:
                qid = conn.execute(
                    "INSERT INTO watch_queries (query, created_at) VALUES ('q', 't')"
                ).lastrowid
                conn.execute(
                    "INSERT INTO feed_entries (query_id, title, url, discovered_at,"
                    " created_at, published_at, first_seen_at, last_seen_at, seen_count,"
                    " last_scan_id, deep_trigger, verdict_confidence, has_factual_claim,"
                    " verdict_basis, marker_points) VALUES (?, 't', 'https://new.invalid/1',"
                    " '2026-01-01', '2026-01-02', '2026-12-01T00:00:00+08:00',"
                    " '2026-12-02T00:00:00+08:00', '2026-12-03T00:00:00+08:00', 5, 7,"
                    " 'marker_triggered', 'high', 1, '含事实陈述', 18)", (qid,))
                conn.execute("DELETE FROM schema_migrations WHERE version = 15")
            self.assertEqual(migrate(conn), 1)
            row = conn.execute("SELECT * FROM feed_entries WHERE url = 'https://new.invalid/1'"
                               ).fetchone()
            self.assertEqual(row["published_at"], "2026-12-01T00:00:00+08:00")
            self.assertEqual(row["first_seen_at"], "2026-12-02T00:00:00+08:00")
            self.assertEqual(row["last_seen_at"], "2026-12-03T00:00:00+08:00")
            self.assertEqual(row["seen_count"], 5)
            self.assertEqual(row["last_scan_id"], 7)
            self.assertEqual(row["deep_trigger"], "marker_triggered")
            self.assertEqual(row["verdict_confidence"], "high")
            self.assertEqual(row["has_factual_claim"], 1)
            self.assertEqual(row["verdict_basis"], "含事实陈述")
            self.assertEqual(row["marker_points"], 18)
            self.assertEqual(migrate(conn), 0)
        finally:
            conn.close()


class TestFeedTimeSemantics(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.store = PlatformStore(Path(self.tmp.name) / "dossier.db")
        self.qid = self.store.add_watch_query("话题A")
        self.s1 = self.store.start_scan_run()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def _add(self, url="https://a.example.com/1", **kw):
        kw.setdefault("discovered_at", "2026-12-01T08:00:00+08:00")
        return self.store.add_feed_entry(query_id=self.qid, title="标题", url=url, **kw)

    def test_add_time_chain_defaults(self):
        eid = self._add(url="https://a.example.com/default")
        row = self.store.get_feed_entry(eid)
        self.assertEqual(row["published_at"], "2026-12-01T08:00:00+08:00")
        self.assertTrue(row["created_at"])
        self.assertEqual(row["first_seen_at"], row["created_at"])     # 同一入库时刻
        self.assertEqual(row["last_seen_at"], row["first_seen_at"])
        self.assertEqual(row["seen_count"], 1)
        self.assertIsNone(row["last_scan_id"])                         # 未给 scan_id

    def test_explicit_times_are_not_overridden(self):
        eid = self._add(
            url="https://a.example.com/explicit", scan_id=self.s1,
            discovered_at="2026-12-18T10:00:00+08:00",
            published_at="2026-12-17T08:00:00+08:00",
            first_seen_at="2026-12-18T10:00:05+08:00",
            last_seen_at="2026-12-18T10:00:09+08:00")
        row = self.store.get_feed_entry(eid)
        self.assertEqual(row["published_at"], "2026-12-17T08:00:00+08:00")
        self.assertEqual(row["first_seen_at"], "2026-12-18T10:00:05+08:00")
        self.assertEqual(row["last_seen_at"], "2026-12-18T10:00:09+08:00")
        self.assertEqual(row["discovered_at"], "2026-12-18T10:00:00+08:00")
        self.assertEqual(row["last_scan_id"], self.s1)                 # 新条目=本轮命中
        self.assertEqual(row["seen_count"], 1)

    def test_cross_scan_hits_use_dedupe_then_touch(self):
        url = "https://a.example.com/repeat?utm_source=x"
        first = self._add(url=url, scan_id=self.s1, e_score=20.0,
                          discovered_at="2026-12-01T08:00:00+08:00",
                          published_at="2026-12-01T07:00:00+08:00",
                          first_seen_at="2026-12-01T09:00:00+08:00",
                          last_seen_at="2026-12-01T09:00:00+08:00")
        s2 = self.store.start_scan_run()
        # 第二轮再次抓到同一 URL：add 仍撞 URL 唯一闸返回 None（不插新行）
        self.assertIsNone(self._add(url=url, scan_id=s2, e_score=60.0))
        # runner 走 touch：只推进最近命中三列
        self.assertEqual(self.store.touch_feed_entry(
            url, seen_at="2026-12-18T11:00:00+08:00", scan_id=s2), first)
        row = self.store.get_feed_entry(first)
        self.assertEqual(row["last_seen_at"], "2026-12-18T11:00:00+08:00")
        self.assertEqual(row["seen_count"], 2)
        self.assertEqual(row["last_scan_id"], s2)
        self.assertEqual(row["first_seen_at"], "2026-12-01T09:00:00+08:00")
        self.assertEqual(row["published_at"], "2026-12-01T07:00:00+08:00")
        self.assertEqual(row["discovered_at"], "2026-12-01T08:00:00+08:00")
        self.assertEqual(row["scan_id"], self.s1)
        self.assertEqual(row["e_score"], 20.0)                         # touch 不改评分
        s3 = self.store.start_scan_run()
        self.assertEqual(self.store.touch_feed_entry(
            url, seen_at="2026-12-19T11:00:00+08:00", scan_id=s3), first)
        row = self.store.get_feed_entry(first)
        self.assertEqual(row["seen_count"], 3)
        self.assertEqual(row["last_scan_id"], s3)
        self.assertEqual(len(self.store.list_feed_entries(limit=20)), 1)

    def test_touch_by_raw_url_only(self):
        url = "https://a.example.com/page?id=1"
        eid = self._add(url=url)
        original_last_seen = self.store.get_feed_entry(eid)["last_seen_at"]
        for variant in ("https://a.example.com/page?id=1&utm_source=feed",
                        "https://a.example.com/page?id=1#top",
                        "https://a.example.com/page?id=2", url + " "):
            self.assertIsNone(self.store.touch_feed_entry(
                variant, seen_at="2026-12-18T11:00:00+08:00", scan_id=self.s1))
        row = self.store.get_feed_entry(eid)
        self.assertEqual(row["seen_count"], 1)
        self.assertEqual(row["last_seen_at"], original_last_seen)
        self.assertEqual(self.store.touch_feed_entry(
            url, seen_at="2026-12-18T11:00:00+08:00", scan_id=self.s1), eid)

    def test_latest_e_record_shape_and_baseline_advance(self):
        """runner 基线：最近一条 e_score 非空记录的 {e_score, entry_id, created_at,
        scan_id}；e_score 为空的新条目不推翻基准，有分的新条目才前移。"""
        self.assertIsNone(self.store.latest_e_record_for_query(self.qid))
        e1 = self._add(url="https://a.example.com/e1", scan_id=self.s1, e_score=40.0)
        rec = self.store.latest_e_record_for_query(self.qid)
        self.assertIsInstance(rec, dict)
        self.assertEqual(set(rec), {"e_score", "entry_id", "created_at", "scan_id"})
        self.assertEqual(rec["e_score"], 40.0)
        self.assertIsInstance(rec["e_score"], float)
        self.assertEqual(rec["entry_id"], e1)
        self.assertEqual(rec["scan_id"], self.s1)
        self.assertEqual(rec["created_at"], self.store.get_feed_entry(e1)["created_at"])
        # 新条目无 e_score → 基准不动
        self._add(url="https://a.example.com/no-e", scan_id=self.s1)
        self.assertEqual(self.store.latest_e_record_for_query(self.qid)["entry_id"], e1)
        # 新条目有 e_score → 基准前移
        s2 = self.store.start_scan_run()
        e3 = self._add(url="https://a.example.com/e3", scan_id=s2, e_score=88.5)
        rec = self.store.latest_e_record_for_query(self.qid)
        self.assertEqual(rec["e_score"], 88.5)
        self.assertEqual(rec["entry_id"], e3)
        self.assertEqual(rec["scan_id"], s2)
        self.assertEqual(rec["created_at"], self.store.get_feed_entry(e3)["created_at"])
        self.assertEqual(self.store.latest_e_for_query(self.qid), 88.5)   # 旧接口兼容
        # 别的查询词互不串基线
        other = self.store.add_watch_query("别的词")
        self.assertIsNone(self.store.latest_e_record_for_query(other))
        # scan_id 可为 None（历史/无轮次）：如实返回 None，不猜
        e4 = self.store.add_feed_entry(query_id=other, title="t",
                                       url="https://b.example.com/1", e_score=12.0)
        rec_other = self.store.latest_e_record_for_query(other)
        self.assertEqual(rec_other["entry_id"], e4)
        self.assertIsNone(rec_other["scan_id"])
        self.assertEqual(rec_other["e_score"], 12.0)

    def test_update_deep_verdict_fields_does_not_touch_time_or_seen(self):
        eid = self._add(url="https://a.example.com/verdict", scan_id=self.s1)
        before = self.store.get_feed_entry(eid)
        self.assertTrue(self.store.update_feed_entry(
            eid, dossier_id=None, deep_trigger="marker_triggered",
            verdict_confidence="high", verdict_basis="含可核查事实",
            has_factual_claim=True, marker_points=15, deep_status="completed",
            deep_reason="completed"))
        row = self.store.get_feed_entry(eid)
        self.assertEqual(row["deep_trigger"], "marker_triggered")
        self.assertEqual(row["deep_reason"], "completed")
        self.assertEqual(row["deep_status"], "completed")
        self.assertEqual(row["verdict_confidence"], "high")
        self.assertEqual(row["verdict_basis"], "含可核查事实")
        self.assertEqual(row["has_factual_claim"], 1)
        self.assertEqual(row["marker_points"], 15)
        for key in ("published_at", "first_seen_at", "last_seen_at", "seen_count",
                    "last_scan_id", "discovered_at", "created_at", "scan_id"):
            self.assertEqual(row[key], before[key], key)
        # 布尔 False 落 0；None 落 NULL（未判定）
        self.assertTrue(self.store.update_feed_entry(eid, has_factual_claim=False))
        self.assertEqual(self.store.get_feed_entry(eid)["has_factual_claim"], 0)
        self.assertTrue(self.store.update_feed_entry(eid, has_factual_claim=None))
        self.assertIsNone(self.store.get_feed_entry(eid)["has_factual_claim"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
