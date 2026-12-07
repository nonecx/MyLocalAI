# -*- coding: utf-8 -*-
"""Web / 身份边界与订阅生命周期修复测试（task D，2026-12-06）。

依据：docs/MyLocalAI-网页端与外发功能修复计划-2026-12-06.md
      阶段 0.6（BUG-08、13/25、N4、N7）、0.7 Web 侧（N1、N2）、1.7（N5、N6）；
      docs/MyLocalAI-修复实施契约-2026-12-06.md 第 2、6、8 节。

覆盖（全部隔离：临时 SQLite + TestClient + mock，不联网、不消耗真实配额）：
  N1  激活档案解析失败 → 503，列表/详情都不返回跨区数据（app / batch / monitor）；
      健康库确实没有激活档案时语义保留（None = 不过滤）。
  N2  角色解析失败 → 受限写 503（不再默认 full）；role_of(None)=""；
      require_role_of 失败抛 ValueError；未知角色 allowlist 全拒。
  N4  建批次异常后并发名额归还：连续失败后仍可正常建批次（不 503）。
  N5  非法/受限 action 先校验后建会话：400 且不新增会话。
  N6  action 预检带目标会话/激活档案角色；受限 action 发流前 400；角色失败 503。
  N7 + BUG-13/25  删除有关联订阅/批次的 profile → 409 并给处理指引，不级联删。
  BUG-08  paused run-now → 409 且零搜索；新建订阅首跑 = created_at + frequency_s；
      暂停/删除/撤权向运行中 worker 发协作取消信号：worker 完成后不写证据、
      不把用户暂停的订阅恢复为 enabled（陈旧快照竞态）。

运行（项目根目录）：
    .venv\\Scripts\\python.exe -X utf8 -m unittest discover -s tests -p "test_web_scope_action_fix.py" -v
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src" / "mylocalai" / "web"))

from mylocalai.core.privacy import DEFAULT_PREFERENCES, PrivacyPreferences  # noqa: E402

ASSISTANT_DIR = ROOT / "src" / "mylocalai" / "assistant"


def _prefs(*, results: bool = True, raw: bool = True, external: bool = True
           ) -> PrivacyPreferences:
    data = json.loads(json.dumps(DEFAULT_PREFERENCES))
    data["save_enabled"] = {"results": results, "raw_input": raw,
                            "external_cache": raw}
    data["external_processing_enabled"] = external
    data["external_processing_providers"] = ["public-search"] if external else []
    return PrivacyPreferences(data)


def _search_payload(urls, domain_scoped: bool = False):
    results = [{"url": u, "title": f"标题{i}", "snippet": "摘要",
                "domain": u.split("/")[2], "domain_tier": "门户",
                "source_kind": "非官方（门户）", "date": None}
               for i, u in enumerate(urls)]
    out = {"query": "q", "results": results,
           "engines": {"360": {"ok": True, "count": len(urls)}}}
    if domain_scoped:
        out["domain_scope_applied"] = True
    return out


def _load_json(name: str) -> dict:
    return json.loads((ASSISTANT_DIR / name).read_text(encoding="utf-8"))


class IsolatedWebBase(unittest.TestCase):
    """临时库 + 全部 web 工厂注入 + TestClient（跨区数据用的"生产形状"）。

    所有 store 共用同一个临时 SQLite（与生产单库形状一致）；每个工厂
    （webapp / batch_api / monitor_api / profiles_api）都替换成临时实例，
    绝不碰真实 data/dossier.db。
    """

    @classmethod
    def setUpClass(cls) -> None:
        try:
            from fastapi.testclient import TestClient
            import app as webapp
        except Exception as exc:  # noqa: BLE001  fastapi 缺失时整组跳过而非报错
            raise unittest.SkipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        cls.TestClient = TestClient
        cls.webapp = webapp

    def setUp(self) -> None:
        from mylocalai.assistant.session_store import SessionStore
        from mylocalai.dossier.batches import BatchStore
        from mylocalai.dossier.profiles import ProfileStore
        from mylocalai.dossier.service import DossierService
        from mylocalai.dossier.store import DossierStore
        from mylocalai.dossier.subscriptions import SubscriptionStore
        from mylocalai.web import batch_api, monitor_api, profiles_api

        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "app.db"
        self.privacy = _prefs()

        self.service = DossierService(DossierStore(self.db), privacy=self.privacy)
        self.addCleanup(self.service.close)
        self.dossiers_store = self.service.store
        self.sessions = SessionStore(self.db)
        self.addCleanup(self.sessions.close)
        self.batch_store = BatchStore(self.db, privacy=self.privacy)
        self.addCleanup(self.batch_store.close)
        self.sub_store = SubscriptionStore(self.db)
        self.addCleanup(self.sub_store.close)
        self.profiles = ProfileStore(self.db)
        self.addCleanup(self.profiles.close)

        # 模块级单例/全局状态复位（不让别的用例的残留影响名额/运行占位）
        batch_api._slots = None
        batch_api._active_batches = 0
        with batch_api._streams_lock:
            batch_api._streams.clear()
        with monitor_api._running_lock:
            monitor_api._running.clear()
            monitor_api._run_tokens.clear()

        for module, attr, value in (
                (self.webapp, "get_dossier_service", lambda: self.service),
                (self.webapp, "get_session_store", lambda: self.sessions),
                (self.webapp, "build_assistant_loop", lambda: None),
                (batch_api, "get_batch_store", lambda: self.batch_store),
                (monitor_api, "get_subscription_store", lambda: self.sub_store),
                (monitor_api, "_dossiers_factory", lambda: self.service),
                (profiles_api, "get_profile_store", lambda: self.profiles)):
            patcher = mock.patch.object(module, attr, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        self.client = self.TestClient(self.webapp.app, raise_server_exceptions=False)
        self.active_profile = self.profiles.active_id()
        self.addCleanup(self._join_batch_workers)

    @staticmethod
    def _join_batch_workers(timeout: float = 10.0) -> None:
        for thread in threading.enumerate():
            if thread.name.startswith("batch-") and thread.is_alive():
                thread.join(timeout)

    # ---- 共享工具 ----

    def seed_region_a(self) -> None:
        """在默认档案（本区）预置档案/批次/订阅，用于"故障不得读到它们"的断言。"""
        self.did = self.dossiers_store.create_dossier(
            "A区档案", "A区原文", input_kind="text")
        self.bid = self.batch_store.create_batch(
            "A区批次", "text", [{"text": "A区材料", "url": ""}])
        self.sub_id = self.sub_store.create_subscription("A区主题", [], [], 3600)
        self.assertEqual(self.dossiers_store.get_dossier(self.did)["profile_id"],
                         self.active_profile)
        self.assertEqual(self.batch_store.get_batch(self.bid)["profile_id"],
                         self.active_profile)
        self.assertEqual(self.sub_store.get_subscription(self.sub_id)["profile_id"],
                         self.active_profile)

    def wait_until(self, predicate, timeout: float = 10.0, label: str = "条件未满足"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.02)
        self.fail(f"{label}（等待 {timeout}s 超时）")


# ===========================================================================
# N1：激活档案解析失败 → 503，绝不退化成全库读取
# ===========================================================================
class TestActiveProfileFailClosed(IsolatedWebBase):
    def test_dossier_and_session_endpoints_503_without_cross_region_data(self):
        """N1（计划 0.7 / 契约 §2、§6）：解析失败 → 503，列表/详情都不返回别区数据。"""
        self.seed_region_a()
        with mock.patch("mylocalai.dossier.profiles.active_profile_id",
                        side_effect=RuntimeError("档案库损坏")):
            for url in ("/api/dossiers", f"/api/dossiers/{self.did}", "/api/sessions"):
                with self.subTest(url=url):
                    resp = self.client.get(url)
                    self.assertEqual(resp.status_code, 503, resp.text)
                    detail = str(resp.json()["detail"])
                    self.assertTrue(detail.strip())
                    self.assertIn("档案", detail)
                    self.assertNotIn("A区", resp.text)   # 不返回跨区数据

    def test_batch_endpoints_503_without_cross_region_data(self):
        self.seed_region_a()
        with mock.patch("mylocalai.dossier.profiles.active_profile_id",
                        side_effect=RuntimeError("档案库损坏")):
            for url in ("/api/batch", f"/api/batch/{self.bid}"):
                with self.subTest(url=url):
                    resp = self.client.get(url)
                    self.assertEqual(resp.status_code, 503, resp.text)
                    self.assertIn("档案", str(resp.json()["detail"]))
                    self.assertNotIn("A区批次", resp.text)

    def test_subscription_endpoints_503_without_cross_region_data(self):
        self.seed_region_a()
        with mock.patch("mylocalai.dossier.profiles.active_profile_id",
                        side_effect=RuntimeError("档案库损坏")):
            for url in ("/api/subscriptions", f"/api/subscriptions/{self.sub_id}"):
                with self.subTest(url=url):
                    resp = self.client.get(url)
                    self.assertEqual(resp.status_code, 503, resp.text)
                    self.assertIn("档案", str(resp.json()["detail"]))
                    self.assertNotIn("A区主题", resp.text)

    def test_healthy_db_without_active_profile_still_unfiltered(self):
        """健康库确实没有激活档案 → 仍返回 None 语义（不过滤），不是 503。"""
        self.seed_region_a()
        with self.profiles._lock, self.profiles._conn:
            self.profiles._conn.execute("DELETE FROM app_state")
            self.profiles._conn.execute("DELETE FROM profiles")
        self.assertIsNone(self.profiles.active_id() or None)

        dossiers = self.client.get("/api/dossiers")
        self.assertEqual(dossiers.status_code, 200, dossiers.text)
        self.assertIn(self.did, [d["id"] for d in dossiers.json()["dossiers"]])
        self.assertEqual(self.client.get(f"/api/dossiers/{self.did}").status_code, 200)

        batches = self.client.get("/api/batch")
        self.assertEqual(batches.status_code, 200, batches.text)
        self.assertIsNone(batches.json()["active_profile_id"])
        self.assertIn(self.bid, [b["id"] for b in batches.json()["batches"]])

        subs = self.client.get("/api/subscriptions")
        self.assertEqual(subs.status_code, 200, subs.text)
        self.assertIsNone(subs.json()["active_profile_id"])
        self.assertIn(self.sub_id, [s["id"] for s in subs.json()["subscriptions"]])


# ===========================================================================
# N2：角色解析失败 → 受限写 503；role_of(None)=""; require_role_of；未知角色全拒
# ===========================================================================
class TestRoleFailClosed(IsolatedWebBase):
    def test_role_of_none_and_missing_profile_returns_unknown(self):
        """role_of(None)/档案不存在 → ""（未知），DEFAULT_ROLE 只用于新建 profile。"""
        from mylocalai.dossier.profiles import DEFAULT_ROLE
        self.assertEqual(self.profiles.role_of(None), "")
        self.assertEqual(self.profiles.role_of(999999), "")
        # 新建 profile 的默认角色仍是 full（DEFAULT_ROLE 的唯一用途）
        pid = self.profiles.create_profile("brand-new", "新档案")
        self.assertEqual(self.profiles.role_of(pid), DEFAULT_ROLE)

    def test_require_role_of_raises_on_unknown_or_failure(self):
        """require_role_of：已知角色返回角色；None/不存在/读失败 → ValueError。"""
        self.assertEqual(self.profiles.require_role_of(self.active_profile), "full")
        with self.assertRaises(ValueError):
            self.profiles.require_role_of(None)
        with self.assertRaises(ValueError):
            self.profiles.require_role_of(999999)
        with mock.patch.object(self.profiles, "get_profile",
                               side_effect=RuntimeError("库不可用")):
            with self.assertRaises(ValueError) as ctx:
                self.profiles.require_role_of(self.active_profile)
        self.assertIn("角色", str(ctx.exception))

    def test_panel_writes_503_on_profile_store_failure(self):
        """N2：角色读取失败 → 受限写 503（不再默认 full），且不落库。"""
        from mylocalai.web import profiles_api
        with mock.patch.object(profiles_api, "get_profile_store",
                               side_effect=RuntimeError("profile 库不可用")):
            batch = self.client.post("/api/batch", json={"items": ["材料甲"]})
            sub = self.client.post("/api/subscriptions",
                                   json={"topic": "某地自来水", "frequency_s": 3600})
        self.assertEqual(batch.status_code, 503, batch.text)
        self.assertIn("角色", str(batch.json()["detail"]))
        self.assertEqual(sub.status_code, 503, sub.text)
        self.assertIn("角色", str(sub.json()["detail"]))
        self.assertEqual(self.batch_store.list_batches(), [])
        self.assertEqual(self.sub_store.list_subscriptions(), [])

    def test_unknown_role_denied_by_action_allowlist(self):
        """N2：allowlist 对未知角色一律拒绝（fail-closed，不回落全局）。"""
        from mylocalai.assistant.loop import AssistantLoop
        from mylocalai.assistant.registry import ToolNotAllowed
        loop = AssistantLoop(rules=_load_json("assistant_rules.json"),
                             prompts=_load_json("prompts.json"))
        for unknown in ("no_such_role", ""):
            with self.subTest(role=unknown):
                with self.assertRaises(ToolNotAllowed):
                    loop.resolve_action({"name": "insights",
                                         "args": {"kind": "patterns"}},
                                        role=unknown)
        # role=None 是"不加角色"的旧调用形状：保持全局口径（逐位不变）
        plan = loop.resolve_action({"name": "insights", "args": {"kind": "patterns"}},
                                   role=None)
        self.assertEqual(plan["kind"], "tools")


# ===========================================================================
# N4：_acquire_slot() 之后的建批次异常必须归还并发名额
# ===========================================================================
class TestBatchSlotRelease(IsolatedWebBase):
    def test_slot_released_when_create_batch_raises(self):
        """N4（计划 0.6 / 契约 §8）：连续两次建批次异常后，第三次仍可正常 202。"""
        from mylocalai.web import batch_api

        real_create = self.batch_store.create_batch
        calls = {"n": 0}

        def _flaky_create(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise RuntimeError("磁盘写失败")
            return real_create(*args, **kwargs)

        worker_calls = []

        def _fake_worker(batch_id, events, profile_id, items=None):
            worker_calls.append({"batch_id": batch_id, "items": items})
            batch_api._release_slot()

        with mock.patch.object(self.batch_store, "create_batch",
                               side_effect=_flaky_create), \
                mock.patch.object(batch_api, "_run_worker", _fake_worker):
            first = self.client.post("/api/batch", json={"items": ["材料甲"]})
            second = self.client.post("/api/batch", json={"items": ["材料甲"]})
            self.assertEqual(first.status_code, 500, first.text)
            self.assertEqual(second.status_code, 500, second.text)
            # 名额已归还：不是 2/2 满载
            self.assertEqual(batch_api._active_batches, 0)
            third = self.client.post("/api/batch", json={"items": ["材料甲"]})
            self.assertEqual(third.status_code, 202, third.text)

        self.wait_until(lambda: batch_api._active_batches == 0,
                        label="第三批次的 worker 未释放名额")
        self.assertEqual(len(worker_calls), 1)
        self.assertEqual(worker_calls[0]["items"][0]["text"], "材料甲")  # BUG-01 内存原文


# ===========================================================================
# N5 + N6：action 先校验后建会话；预检带角色；受限 action 发流前 400
# ===========================================================================
class _StubActionLoop:
    """web 层 action 预检测试用的最小 loop 替身（角色白名单语义与 router 同向）。"""

    ALLOWED = {
        "full": {"compute_heat", "insights", "compare_dossiers"},
        "analyst": {"compute_heat", "insights", "compare_dossiers"},
        "monitor": {"compute_heat", "insights"},
        "layperson": {"compute_heat"},
    }

    def __init__(self) -> None:
        self.calls = []
        self.handled = 0

    def resolve_action(self, action, role=None):
        from mylocalai.assistant.registry import ValidationError
        from mylocalai.assistant.registry import ToolNotAllowed
        name = str((action or {}).get("name") or "")
        self.calls.append({"name": name, "role": role})
        if not name:
            raise ValidationError("action 缺少 name")
        if name == "no_such_tool":
            raise ToolNotAllowed(f"未注册的工具: {name}")
        if not role:
            raise ToolNotAllowed("未知角色，拒绝结构化 action（fail-closed）")
        if name not in self.ALLOWED.get(str(role), set()):
            raise ToolNotAllowed(f"工具不在允许清单: {name}")
        return {"kind": "tools"}

    def handle(self, session_id, user_text, events, cancel_check, action=None):
        self.handled += 1
        events.emit("meta", session_id=session_id, run_id=None)
        events.emit("done", cost={"requests": 0, "tokens": 0})
        return {"session_id": session_id, "action": (action or {}).get("name", "")}


class TestChatActionPrevalidation(IsolatedWebBase):
    def setUp(self) -> None:
        super().setUp()
        from mylocalai.web import profiles_api
        self.profiles_api = profiles_api
        self.loop = _StubActionLoop()
        patcher = mock.patch.object(self.webapp, "build_assistant_loop",
                                    lambda: self.loop)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post_chat(self, **body):
        return self.client.post("/api/chat", json=body)

    def test_unknown_action_400_and_no_session_created(self):
        """N5（计划 1.7 / 契约 §2）：非法 action → 400，且不新增空会话。"""
        resp = self.post_chat(message="人类可读说明",
                              action={"name": "no_such_tool", "args": {}})
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertTrue(resp.headers["content-type"].startswith("application/json"))
        self.assertIn("action", str(resp.json()["detail"]))
        self.assertEqual(self.sessions.list_sessions(), [], "失败请求不该建会话")
        self.assertEqual(self.loop.handled, 0, "非法 action 不得进入 SSE 执行")

    def test_restricted_action_new_session_400_without_session(self):
        """N6：新会话用激活档案角色预检；受限 action 发流前 400，不建会话。"""
        mon = self.profiles.create_profile("mon-ws", "监测区", "monitor")
        self.profiles.set_active(mon)
        self.addCleanup(self.profiles.set_active, self.active_profile)
        resp = self.post_chat(message="比对一下",
                              action={"name": "compare_dossiers", "args": {}})
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertIn("允许清单", str(resp.json()["detail"]))
        self.assertEqual(self.loop.calls[-1]["role"], "monitor")
        self.assertEqual(self.sessions.list_sessions(), [])
        self.assertEqual(self.loop.handled, 0)

    def test_existing_session_uses_session_role(self):
        """N6：目标会话已存在 → 用 session_profile 的角色预检（不是激活档案）。"""
        mon = self.profiles.create_profile("mon-session", "监测会话区", "monitor")
        self.profiles.set_active(mon)
        self.addCleanup(self.profiles.set_active, self.active_profile)
        sid = self.sessions.create_session("监测会话", profile_id=mon)
        resp = self.post_chat(session_id=sid, message="比对一下",
                              action={"name": "compare_dossiers", "args": {}})
        self.assertEqual(resp.status_code, 400, resp.text)
        self.assertEqual(self.loop.calls[-1]["role"], "monitor")
        self.assertEqual(self.sessions.messages(sid), [])
        self.assertEqual(self.loop.handled, 0)

    def test_allowed_action_streams_with_role(self):
        """N6 正向：full 角色下受限 action 通过预检并发流（200 SSE）。"""
        sid = self.sessions.create_session("全能力会话")
        resp = self.post_chat(session_id=sid, message="比对一下",
                              action={"name": "compare_dossiers", "args": {}})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.headers["content-type"].startswith("text/event-stream"))
        self.assertEqual(self.loop.calls[-1]["role"], "full")
        self.assertEqual(self.loop.handled, 1)
        self.assertIn("event: meta", resp.text)

    def test_role_resolution_failure_503_no_session(self):
        """N6：新会话角色解析失败 → 503（不授予 full），且不建会话。"""
        with mock.patch.object(self.profiles_api, "get_profile_store",
                               side_effect=RuntimeError("角色库不可用")):
            resp = self.post_chat(message="算关注度",
                                  action={"name": "compute_heat",
                                          "args": {"x": 1, "y": 2, "z": 3}})
        self.assertEqual(resp.status_code, 503, resp.text)
        self.assertTrue(resp.headers["content-type"].startswith("application/json"))
        self.assertEqual(self.sessions.list_sessions(), [])
        self.assertEqual(self.loop.calls, [])
        self.assertEqual(self.loop.handled, 0)

    def test_existing_session_role_unknown_503(self):
        """N6：会话归属角色未知（如档案已删）→ 503，不冒充 full。"""
        sid = self.sessions.create_session("孤儿归属会话")
        with mock.patch.object(self.sessions, "session_profile",
                               return_value={"profile_id": None, "role": ""}):
            resp = self.post_chat(session_id=sid, message="算关注度",
                                  action={"name": "compute_heat",
                                          "args": {"x": 1, "y": 2, "z": 3}})
        self.assertEqual(resp.status_code, 503, resp.text)
        self.assertEqual(self.loop.handled, 0)


# ===========================================================================
# N7 + BUG-13/25：删除 profile 前检查 subscriptions / batches
# ===========================================================================
class TestProfileDeleteGuard(IsolatedWebBase):
    def test_delete_profile_with_subscription_409_with_guidance(self):
        """BUG-13/25：有关联订阅 → 409 + 处理指引，不级联删历史。"""
        pid = self.profiles.create_profile("sub-ws", "订阅区", "monitor")
        sub_id = self.sub_store.create_subscription("别区主题", [], [], 3600,
                                                    profile_id=pid)
        resp = self.client.delete(f"/api/profiles/{pid}")
        self.assertEqual(resp.status_code, 409, resp.text)
        detail = str(resp.json()["detail"])
        self.assertIn("订阅", detail)
        self.assertTrue(detail.strip())
        self.assertIsNotNone(self.profiles.get_profile(pid))       # 档案还在
        self.assertIsNotNone(self.sub_store.get_subscription(sub_id))  # 订阅没被级联删

    def test_delete_profile_with_batch_raw_text_409_with_guidance(self):
        """N7：有关联批次（含已保存的明文原文）→ 409，不把原文变成孤儿。"""
        pid = self.profiles.create_profile("batch-ws", "材料区", "analyst")
        bid = self.batch_store.create_batch(
            "含原文批次", "text", [{"text": "秘密材料原文", "url": ""}],
            profile_id=pid)
        items = self.batch_store.items(bid)
        self.assertEqual(items[0]["raw_text"], "秘密材料原文")   # 原文确实在库
        resp = self.client.delete(f"/api/profiles/{pid}")
        self.assertEqual(resp.status_code, 409, resp.text)
        detail = str(resp.json()["detail"])
        self.assertIn("批次", detail)
        self.assertIn("原文", detail)
        self.assertIsNotNone(self.profiles.get_profile(pid))
        self.assertEqual(self.batch_store.items(bid)[0]["raw_text"], "秘密材料原文")

    def test_delete_profile_with_url_only_batch_409(self):
        """任意关联批次都阻塞（不只是含 raw_text 的那些）。"""
        pid = self.profiles.create_profile("url-batch", "链接批次区", "analyst")
        self.batch_store.create_batch(
            "链接批次", "urls", [{"text": "", "url": "https://example.com/x"}],
            profile_id=pid)
        resp = self.client.delete(f"/api/profiles/{pid}")
        self.assertEqual(resp.status_code, 409, resp.text)
        self.assertIn("批次", str(resp.json()["detail"]))

    def test_delete_empty_profile_still_works(self):
        """没有关联数据时仍可删除（失败方向只加保护，不阻塞正常路径）。"""
        pid = self.profiles.create_profile("empty-ws", "空档案")
        resp = self.client.delete(f"/api/profiles/{pid}")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertIsNone(self.profiles.get_profile(pid))


# ===========================================================================
# BUG-08：订阅首跑时间 / paused run-now / 协作取消
# ===========================================================================
class TestSubscriptionLifecycle(IsolatedWebBase):
    def setUp(self) -> None:
        super().setUp()
        from mylocalai.web import monitor_api
        self.monitor_api = monitor_api
        self.authorized = _prefs()
        # 阻塞检索用：测试里在 with 块内等 entered、写操作完再 release；
        # 即便用例中途失败，cleanup 也能 release，不把 worker 留给后续用例。
        self._entered = threading.Event()
        self._release = threading.Event()
        self.addCleanup(self._drain_runs)

    def _drain_runs(self) -> None:
        self._release.set()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and self.monitor_api._run_tokens:
            time.sleep(0.02)
        with self.monitor_api._running_lock:
            self.monitor_api._running.clear()
            self.monitor_api._run_tokens.clear()

    def _new_sub(self, frequency_s: int = 3600) -> int:
        return self.sub_store.create_subscription("某地自来水", [], [],
                                                  frequency_s,
                                                  profile_id=self.active_profile)

    def test_first_run_time_is_created_plus_frequency(self):
        """BUG-08（计划第五节决策 1 / 契约 §8）：首跑 = created_at + frequency_s。"""
        sub_id = self._new_sub(1800)
        row = self.sub_store.get_subscription(sub_id)
        created = datetime.fromisoformat(row["created_at"])
        first_run = datetime.fromisoformat(row["next_run_at"])
        self.assertEqual((first_run - created).total_seconds(), 1800)
        # 创建瞬间不到期（旧行为是"创建即到期"）
        self.assertEqual(self.sub_store.due_subscriptions(row["created_at"]), [])
        self.assertEqual(
            [s["id"] for s in self.sub_store.due_subscriptions(
                first_run.isoformat(timespec="seconds"))], [sub_id])

    def test_paused_run_now_409_and_zero_search(self):
        """BUG-08：paused 订阅 run-now → 409，且零搜索、不写运行记录。"""
        sub_id = self._new_sub()
        paused = self.client.put(f"/api/subscriptions/{sub_id}",
                                 json={"enabled": False})
        self.assertEqual(paused.status_code, 200, paused.text)
        with mock.patch("mylocalai.retrieval.search.search_all") as search:
            resp = self.client.post(f"/api/subscriptions/{sub_id}/run-now")
        self.assertEqual(resp.status_code, 409, resp.text)
        self.assertIn("暂停", str(resp.json()["detail"]))
        search.assert_not_called()
        self.assertEqual(self.sub_store.runs(sub_id), [])
        self.assertEqual(self.monitor_api._run_tokens, {})

    def test_pause_during_run_cancels_evidence_and_keeps_paused(self):
        """BUG-08 陈旧快照竞态：运行中暂停 → 不再写证据，且不被旧快照恢复 enabled。"""
        sub_id = self._new_sub()
        entered, release = self._entered, self._release

        def _blocking_search(query, k=8, domains=None):
            entered.set()
            self.assertTrue(release.wait(10), "测试未释放检索阻塞")
            return _search_payload(["https://gov.cn/a"])

        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=self.authorized), \
                mock.patch("mylocalai.retrieval.search.search_all", _blocking_search):
            resp = self.client.post(f"/api/subscriptions/{sub_id}/run-now")
            self.assertEqual(resp.status_code, 202, resp.text)
            self.assertTrue(entered.wait(10), "检索未开始")
            paused = self.client.put(f"/api/subscriptions/{sub_id}",
                                     json={"enabled": False})
            self.assertEqual(paused.status_code, 200, paused.text)
            release.set()
            self.wait_until(lambda: not self.monitor_api._run_tokens,
                            label="worker 未收尾")

        row = self.sub_store.get_subscription(sub_id)
        self.assertFalse(row["enabled"], "旧快照不得把用户暂停的订阅恢复为 enabled")
        self.assertIn(str(row["last_status"]), ("partial", "ok"))
        # 取消后不再写证据：订阅专属监测档案一条都不该出现
        self.assertEqual(self.dossiers_store.list_dossiers(limit=20), [],
                         "取消轮不得再写证据/建档")

    def test_delete_during_run_cancels_and_writes_no_evidence(self):
        """BUG-08：删除运行中的订阅 → 协作取消，worker 不再写证据。"""
        sub_id = self._new_sub()
        entered, release = self._entered, self._release

        def _blocking_search(query, k=8, domains=None):
            entered.set()
            self.assertTrue(release.wait(10), "测试未释放检索阻塞")
            return _search_payload(["https://gov.cn/b"])

        with mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=self.authorized), \
                mock.patch("mylocalai.retrieval.search.search_all", _blocking_search):
            resp = self.client.post(f"/api/subscriptions/{sub_id}/run-now")
            self.assertEqual(resp.status_code, 202, resp.text)
            self.assertTrue(entered.wait(10), "检索未开始")
            deleted = self.client.delete(f"/api/subscriptions/{sub_id}")
            self.assertEqual(deleted.status_code, 200, deleted.text)
            release.set()
            self.wait_until(lambda: not self.monitor_api._run_tokens,
                            label="worker 未收尾")

        self.assertIsNone(self.sub_store.get_subscription(sub_id))
        self.assertEqual(self.dossiers_store.list_dossiers(limit=20), [],
                         "已删除订阅的 worker 不得再写证据")

    def test_authorization_revoked_during_run_writes_no_evidence(self):
        """BUG-08：运行中撤权（外部授权被关）→ 协作取消，不再写证据。"""
        sub_id = self._new_sub()
        entered, release = self._entered, self._release
        state = {"prefs": self.authorized}

        def _prefs_now():
            return state["prefs"]

        def _blocking_search(query, k=8, domains=None):
            entered.set()
            self.assertTrue(release.wait(10), "测试未释放检索阻塞")
            return _search_payload(["https://gov.cn/c"])

        with mock.patch("mylocalai.core.privacy.load_preferences",
                        side_effect=_prefs_now), \
                mock.patch("mylocalai.retrieval.search.search_all", _blocking_search):
            resp = self.client.post(f"/api/subscriptions/{sub_id}/run-now")
            self.assertEqual(resp.status_code, 202, resp.text)
            self.assertTrue(entered.wait(10), "检索未开始")
            state["prefs"] = _prefs(external=False)      # 撤权
            release.set()
            self.wait_until(lambda: not self.monitor_api._run_tokens,
                            label="worker 未收尾")

        self.assertEqual(self.dossiers_store.list_dossiers(limit=20), [],
                         "撤权后取消轮不得再写证据")
        # 用户没有暂停 → enabled 保持（撤权只拦后续外发/写入，不静默改订阅状态）
        self.assertTrue(self.sub_store.get_subscription(sub_id)["enabled"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
