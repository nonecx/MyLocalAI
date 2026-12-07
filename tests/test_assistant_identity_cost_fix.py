# -*- coding: utf-8 -*-
"""B 助手核心修复定向测试（2026-12-06，修复计划 0.7 / 1.7 / 2.1 / 2.2）。

覆盖四项：
  1. BUG-14/26 助手侧 fail-closed：生产路径会话归属解析异常/会话不存在时跨档案工具
     拒绝执行、发出安全降级事件；profile_id=None 不再当通行证；旧测试替身只在显式
     allow_unscoped_profile 开关下保留旧口径。
  2. N6 resolve_action 角色预检：role 给定时按角色 allowlist 校验、预检即抛
     ToolNotAllowed（web 转 400）；role=None 保持旧全局口径；HTTP 层预检与执行侧
     同源，不出现"预检过、200+internal 执行拒"分叉。
  3. N10 并发的回合分段计量：route/tool/narration/summary 四段用 llm_client 线程本地
     usage_mark/usage_since，两个线程各跑一个回合不串账；回合末把 segments +
     complete 交 SessionStore.record_turn_cost（用带同名方法的假 store 注入）。
  4. BUG-19 compute_heat 零 LLM：结构化热度 action 完成公式与卡片后用本地模板回复，
     不进 _narrate、整轮 requests=0/tokens=0，卡片/digest/回复的公式依据/参数/as_of
     一致。

全离线：LLM/引擎全部 stub，档案/会话库用 tempfile 临时 SQLite，不联网。
运行（项目根目录、Windows）：
    .venv\\Scripts\\python.exe -X utf8 -m unittest discover -s tests -p "test_assistant_identity_cost_fix.py" -v
"""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import mylocalai.assistant as assistant_pkg  # noqa: E402
from mylocalai.assistant import loop as loop_mod  # noqa: E402
from mylocalai.assistant.events import EventStream  # noqa: E402
from mylocalai.assistant.loop import AssistantLoop  # noqa: E402
from mylocalai.assistant.registry import ToolNotAllowed  # noqa: E402
from mylocalai.assistant.session_store import SessionStore  # noqa: E402
from mylocalai.dossier.profiles import ProfileStore  # noqa: E402
from mylocalai.dossier.service import DossierService  # noqa: E402
from mylocalai.dossier.store import DossierStore  # noqa: E402
from mylocalai.llm import llm_client  # noqa: E402

ASSISTANT_DIR = Path(assistant_pkg.__file__).resolve().parent


def _load_json(name: str) -> dict:
    return json.loads((ASSISTANT_DIR / name).read_text(encoding="utf-8"))


def stub_route(obj):
    """可编程 route_llm 桩：记录调用并返回固定路由结果（dict 顶层带工具参数）。"""
    calls = []

    def _route(system, user):
        calls.append({"system": system, "user": user})
        return (dict(obj) if isinstance(obj, dict) else obj, "")

    _route.calls = calls
    return _route


def stub_narrate(text="结论见上方卡片。"):
    calls = []

    def _narrate(system, user):
        calls.append({"system": system, "user": user})
        return (text, "")

    _narrate.calls = calls
    return _narrate


def stub_summarize(text="摘要"):
    calls = []

    def _summarize(system, user):
        calls.append({"system": system, "user": user})
        return (text, "")

    _summarize.calls = calls
    return _summarize


def stub_heat_formula(x, y, z):
    """compute_heat 的确定性公式桩（形状与 attention.score_detail 一致）。"""
    return {"x": float(x), "y": float(y), "z": float(z), "score": 51.2,
            "band": "中热", "profile": "spec", "proxy_flags": [], "degraded": False}


class _TurnCostRecorder:
    """假 SessionStore 成本接口（契约第 4 节）：记录 record_turn_cost 的每回合入参。"""

    def __init__(self) -> None:
        self.calls = []
        self._lock = threading.Lock()

    def __call__(self, session_id, turn_id, segments, complete):
        with self._lock:
            self.calls.append({"session_id": int(session_id), "turn_id": str(turn_id),
                               "segments": {k: dict(v) for k, v in segments.items()},
                               "complete": bool(complete)})

    def by_session(self, session_id: int):
        return [c for c in self.calls if c["session_id"] == int(session_id)]


class _LegacyStubSessions:
    """旧测试替身：不实现 session_profile（v6 前的会话库形状）。"""

    def __init__(self) -> None:
        self._messages = []

    def add_message(self, session_id, role, content, kind="text", tool_run_id=None):
        self._messages.append({"role": role, "kind": kind, "content": content})

    def messages(self, session_id):
        return list(self._messages)

    def start_run(self, session_id, tool, args, plan_id=None, step_id=None):
        return 1

    def finish_run(self, run_id, **kwargs):
        return None

    def runs_for_session(self, session_id):
        return []


class AssistantFixBase(unittest.TestCase):
    """公共夹具：同库临时 SQLite + 真实会话/档案/Profile 库 + 包内 rules/prompts。"""

    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CHAT_TURN_DEADLINE_S", None)
        # llm 本地状态隔离（沿 test_cost_accounting 手法）：模型注册表指向临时空文件，
        # 任何"真实 LLM"尝试都会确定性失败而不是打到开发机配置的提供方。
        base = Path(self.tmp.name)
        os.environ["MYLOCALAI_MODELS_PATH"] = str(base / "models.json")
        os.environ["MYLOCALAI_MODEL_SECRETS_PATH"] = str(base / "secrets.json")
        os.environ["MYLOCALAI_PRIVACY_PREFERENCES_PATH"] = str(base / "privacy.json")
        llm_client.reset_cache()
        self.addCleanup(llm_client.reset_cache)
        llm_client.usage_reset()
        self.addCleanup(llm_client.usage_reset)

        db = base / "app.db"
        self.sessions = SessionStore(db)
        self.addCleanup(self.sessions.close)
        self.dossiers = DossierService(DossierStore(db))
        self.addCleanup(self.dossiers.close)
        self.profiles = ProfileStore(db)
        self.addCleanup(self.profiles.close)
        self.rules = _load_json("assistant_rules.json")
        # 指纹闸与本文件无关：阈值 >1.0 永不达阈 = 关闸（避免路由回合被秒回闸旁过）
        self.rules["fingerprint_threshold"] = 1.1
        self.prompts = _load_json("prompts.json")
        self.default_pid = self.profiles.active_id()
        self.session_id = self.sessions.create_session("助手修复会话")

    def make_loop(self, services, sessions=None, dossiers=None, **kwargs):
        return AssistantLoop(sessions=sessions if sessions is not None else self.sessions,
                             dossiers=dossiers if dossiers is not None else self.dossiers,
                             services=services, rules=self.rules, prompts=self.prompts,
                             **kwargs)

    @staticmethod
    def events_of(stream: EventStream):
        return stream.snapshot()


# ===========================================================================
# 1. BUG-14/26：助手侧身份 fail-closed
# ===========================================================================

class TestProfileIdentityFailClosed(AssistantFixBase):
    def setUp(self) -> None:
        super().setUp()
        self.second_pid = self.profiles.create_profile("second", "第二工作区", "full")
        self.own_dossier = self.dossiers.store.create_dossier(
            "本区档案", "本区档案原文", profile_id=self.default_pid)
        self.foreign_dossier = self.dossiers.store.create_dossier(
            "外区档案", "外区档案原文", profile_id=self.second_pid)

    def _run_get_dossier(self, dossier_id, sessions=None, allow_unscoped_profile=False):
        """跑一个"按档案号取档案"的**路由**回合（预算/指纹闸已隔离）。"""
        route = stub_route({"action": "get_dossier", "id": int(dossier_id)})
        narrate_calls = []

        def _echo_narrate(system, user):
            narrate_calls.append({"system": system, "user": user})
            return (str(user)[-500:], "")

        _echo_narrate.calls = narrate_calls
        loop = self.make_loop({"route_llm": route, "narrate_llm": _echo_narrate},
                              sessions=sessions,
                              allow_unscoped_profile=allow_unscoped_profile)
        stream = EventStream()
        out = loop.handle(self.session_id, "看看那条档案", stream, None)
        return out, self.events_of(stream)

    def _run_plan_direct(self, dossier_id, sessions=None, allow_unscoped_profile=False):
        """直接给 _turn 一个既有工具计划（模拟指纹旁过/待决旁过等不经路由的计划来源）。"""
        loop = self.make_loop({"route_llm": stub_route({"action": "chitchat", "reply": "嗯。"}),
                               "narrate_llm": stub_narrate("叙述")},
                              sessions=sessions,
                              allow_unscoped_profile=allow_unscoped_profile)
        stream = EventStream()
        result = {"session_id": self.session_id, "reply": "", "action": "",
                  "card": None, "tool_run_id": None, "dossier_id": None,
                  "degraded": False, "cost": {"requests": 0, "tokens": 0}}
        loop._turn(self.session_id, "说明", stream, None, result,
                   action_plan={"kind": "tools",
                                "steps": [{"action": "get_dossier",
                                           "args": {"id": int(dossier_id)}}]},
                   turn_cost=loop_mod._TurnCost())
        return result, self.events_of(stream)

    def test_resolution_error_denies_tool_plan_at_execution(self):
        """身份解析异常 + 既有工具计划（指纹/待决旁过）→ 执行侧拒绝 + 安全降级事件。"""
        store_calls = []
        real_get = self.dossiers.store.get_dossier

        def _spy(dossier_id):
            store_calls.append(int(dossier_id))
            return real_get(dossier_id)

        with mock.patch.object(self.sessions, "session_profile",
                               side_effect=RuntimeError("会话库故障（测试注入）")), \
             mock.patch.object(self.dossiers.store, "get_dossier", side_effect=_spy):
            out, events = self._run_plan_direct(self.foreign_dossier)
        names = [e["event"] for e in events]
        self.assertIn("error", names)
        err = next(e for e in events if e["event"] == "error")
        self.assertEqual(err["code"], "profile_unresolved")
        self.assertTrue(err["recoverable"])
        self.assertIn("工作区归属无法确认", err["message"])
        # 拒绝执行：一次档案库读取都没发生（零跨档案读取），也没有卡片
        self.assertEqual(store_calls, [])
        self.assertIsNone(out["card"])
        self.assertTrue(out["degraded"])
        self.assertIn("已按安全策略拒绝", out["reply"])
        # 只有拒绝回合，绝不泄露外区档案标题
        self.assertNotIn("外区档案", json.dumps(events, ensure_ascii=False))

    def test_resolution_error_route_path_executes_no_tool(self):
        """身份不可用时路由层也 fail-closed（未知角色 → 空白名单）：零工具执行。"""
        store_calls = []
        real_get = self.dossiers.store.get_dossier

        def _spy(dossier_id):
            store_calls.append(int(dossier_id))
            return real_get(dossier_id)

        with mock.patch.object(self.sessions, "session_profile",
                               side_effect=RuntimeError("会话库故障（测试注入）")), \
             mock.patch.object(self.dossiers.store, "get_dossier", side_effect=_spy):
            out, events = self._run_get_dossier(self.foreign_dossier)
        self.assertNotIn("tool_start", [e["event"] for e in events])
        self.assertEqual(store_calls, [])
        self.assertIsNone(out["card"])

    def test_session_missing_like_row_denies_instead_of_passport(self):
        """session_profile 返回空（会话不存在/无归属行）→ 同一条安全降级，不放行。"""
        with mock.patch.object(self.sessions, "session_profile", return_value={}):
            out, events = self._run_plan_direct(self.own_dossier)
        self.assertTrue(any(e.get("code") == "profile_unresolved"
                            for e in events if e["event"] == "error"))
        self.assertIsNone(out["card"])
        self.assertTrue(out["degraded"])

    def test_profile_id_none_is_not_a_passport(self):
        """归属行存在但 profile_id=None（异常旧行）→ 生产路径同样拒绝，不当通行证。"""
        with mock.patch.object(self.sessions, "session_profile",
                               return_value={"profile_id": None, "role": "full"}):
            out, events = self._run_plan_direct(self.own_dossier)
        self.assertTrue(any(e.get("code") == "profile_unresolved"
                            for e in events if e["event"] == "error"))
        self.assertIsNone(out["card"])

    def test_legacy_stub_without_switch_is_fail_closed(self):
        """旧替身（无 session_profile）未打开显式开关 → 生产默认仍 fail-closed。"""
        out, events = self._run_plan_direct(self.own_dossier,
                                            sessions=_LegacyStubSessions())
        self.assertTrue(any(e.get("code") == "profile_unresolved"
                            for e in events if e["event"] == "error"))
        self.assertIsNone(out["card"])

    def test_legacy_stub_with_explicit_switch_keeps_old_behavior(self):
        """显式 allow_unscoped_profile=True（仅测试注入）→ 旧替身行为逐位不变。"""
        out, events = self._run_plan_direct(self.own_dossier,
                                            sessions=_LegacyStubSessions(),
                                            allow_unscoped_profile=True)
        self.assertEqual(out["dossier_id"], self.own_dossier)
        self.assertFalse(any(e.get("code") == "profile_unresolved"
                             for e in events if e["event"] == "error"))
        # 路由通道同口径：显式开关下旧替身仍能经路由拿到工具（role 按 full 兼容）
        out2, events2 = self._run_get_dossier(self.own_dossier,
                                              sessions=_LegacyStubSessions(),
                                              allow_unscoped_profile=True)
        self.assertEqual(out2["dossier_id"], self.own_dossier)

    def test_resolved_identity_reads_own_and_hides_foreign(self):
        """身份正常：本区档案可读；别区档案仍按"不存在"（不泄露存在性）。"""
        out, _ = self._run_get_dossier(self.own_dossier)
        self.assertEqual(out["dossier_id"], self.own_dossier)
        self.assertNotIn("不存在", out["reply"])

        out2, events2 = self._run_get_dossier(self.foreign_dossier)
        self.assertIsNone(out2["dossier_id"])
        self.assertIn("不存在", out2["reply"])
        self.assertFalse(any(e.get("code") == "profile_unresolved"
                             for e in events2 if e["event"] == "error"))


# ===========================================================================
# 2. N6：resolve_action 角色预检（web 预检=执行同一 allowlist 来源）
# ===========================================================================

class TestActionRolePreflight(AssistantFixBase):
    def _session_for_role(self, role: str) -> int:
        pid = self.profiles.create_profile(f"ws-{role}", f"{role} 区", role)
        return self.sessions.create_session(f"{role} 会话", profile_id=pid)

    def test_role_allowlist_rejects_restricted_action_at_preflight(self):
        """monitor 角色预检 compare_dossiers（仅 analyst/full）→ 预检即抛 ToolNotAllowed。"""
        loop = self.make_loop({})
        action = {"name": "compare_dossiers", "args": {"left_id": 1, "right_id": 2}}
        with self.assertRaises(ToolNotAllowed):
            loop.resolve_action(action, role="monitor")
        # 同角色放行本角色允许的只读工具（证明不是一刀切拒绝）
        plan = loop.resolve_action({"name": "event_timeline", "args": {"query": "某事"}},
                                   role="monitor")
        self.assertEqual(plan["kind"], "tools")
        self.assertEqual(plan["steps"][0]["action"], "event_timeline")

    def test_role_none_keeps_legacy_global_allowlist(self):
        """role=None → 旧全局口径（compare_dossiers 是全局只读工具，放行）。"""
        loop = self.make_loop({})
        plan = loop.resolve_action({"name": "compare_dossiers",
                                    "args": {"left_id": 1, "right_id": 2}})
        self.assertEqual(plan["steps"][0]["action"], "compare_dossiers")

    def test_known_role_list_matches_router_allowlist_source(self):
        """执行/预检同一 allowlist 来源：resolve_action 的判定与 router._role_allowlist 一致。"""
        from mylocalai.assistant import router as router_mod
        loop = self.make_loop({})
        cases = (
            ("layperson", "get_dossier", {"id": 1}),
            ("analyst", "compare_dossiers", {"left_id": 1, "right_id": 2}),
            ("monitor", "event_timeline", {"query": "某事件"}),
        )
        for role, tool, args in cases:
            allow = router_mod._role_allowlist(self.rules, role)
            self.assertIn(tool, allow)
            plan = loop.resolve_action({"name": tool, "args": args}, role=role)
            self.assertEqual(plan["steps"][0]["action"], tool)
        # 交叉受限：layperson 无 compare_dossiers / monitor 无 compare_dossiers →
        # 预检即抛（与 router 白名单同源，不复制规则表）
        for role, tool, args in (("layperson", "compare_dossiers",
                                  {"left_id": 1, "right_id": 2}),
                                 ("monitor", "compare_dossiers",
                                  {"left_id": 1, "right_id": 2})):
            self.assertNotIn(tool, router_mod._role_allowlist(self.rules, role))
            with self.assertRaises(ToolNotAllowed):
                loop.resolve_action({"name": tool, "args": args}, role=role)

    def test_handle_action_preflight_uses_session_role(self):
        """handle(action=...) 预检用会话角色：monitor 会话提交受限 action → 立即抛（无事件）。"""
        sid = self._session_for_role("monitor")
        loop = self.make_loop({"route_llm": stub_route({"action": "chitchat", "reply": "嗯。"})})
        stream = EventStream()
        with self.assertRaises(ToolNotAllowed):
            loop.handle(sid, "前端说明", stream, None,
                        action={"name": "compare_dossiers",
                                "args": {"left_id": 1, "right_id": 2}})
        # 预检失败必须发生在开流之前：没有 meta/status/error 任何事件
        self.assertEqual(self.events_of(stream), [])

    def test_handle_action_preflight_fails_closed_when_identity_unknown(self):
        """会话不存在/无归属 → action 预检也 fail-closed（400 语义），不落到执行侧。"""
        loop = self.make_loop({"route_llm": stub_route({"action": "chitchat", "reply": "嗯。"})})
        stream = EventStream()
        with self.assertRaises(ToolNotAllowed):
            loop.handle(987654, "前端说明", stream, None,
                        action={"name": "compute_heat", "args": {"x": 1, "y": 2, "z": 3}})
        self.assertEqual(self.events_of(stream), [])


# ===========================================================================
# 3. N10：并发回合分段计量（线程本地，不串账）
# ===========================================================================

class TestTurnCostSegments(AssistantFixBase):
    def setUp(self) -> None:
        super().setUp()
        self.recorder = _TurnCostRecorder()
        self.sessions.record_turn_cost = self.recorder

    def test_segments_persisted_with_route_tool_narration_summary(self):
        """单回合四段成本如实落库：route/tool/narration 各记真实增量，字段名按契约。"""
        sid = self.sessions.create_session("分段会话")

        def route_llm(system, user):
            llm_client.record_usage(1, 7)          # 路由段：1 次上游 + 7 tokens
            return ({"action": "verify_claim", "text": "网传某说法"}, "")

        def verify(text, deep=False, on_component_done=None, cancel_check=None):
            llm_client.record_usage(1, 40)          # 工具段
            return {"label": "疑似谣言", "risk_score": 62, "signals": [],
                    "degraded_components": [], "agent_error": "", "llm_turns": 3,
                    "digest": "工具摘要", "card": None, "cost": {"requests": 0, "tokens": 0},
                    "dossier_id": None}

        def narrate(system, user):
            llm_client.record_usage(1, 10)          # 叙述段
            return ("结论如上。", "")

        loop = self.make_loop({"route_llm": route_llm, "verify": verify,
                               "narrate_llm": narrate})
        out = loop.handle(sid, "核查这条", EventStream(), None)

        calls = self.recorder.by_session(sid)
        self.assertEqual(len(calls), 1)
        record = calls[0]
        self.assertTrue(record["turn_id"])
        self.assertTrue(record["complete"])
        self.assertEqual(set(record["segments"]),
                         {"route", "tool", "narration", "summary"})
        self.assertEqual(record["segments"]["route"], {"requests": 1, "tokens": 7})
        self.assertEqual(record["segments"]["tool"], {"requests": 1, "tokens": 40})
        self.assertEqual(record["segments"]["narration"], {"requests": 1, "tokens": 10})
        self.assertEqual(record["segments"]["summary"], {"requests": 0, "tokens": 0})
        # done.cost 口径不变（仍是本回合真实总量，向后兼容）
        self.assertEqual(out["cost"], {"requests": 3, "tokens": 57})

    def test_coarse_fallback_marks_turn_incomplete(self):
        """计数面不可用 → 粗口径 + complete=False（如实标注不完整，不补造）。"""
        sid = self.sessions.create_session("粗口径会话")

        def _boom():
            raise RuntimeError("计数面不可用（测试注入）")

        def route_llm(system, user):
            return ({"action": "chitchat", "reply": ""}, "")

        def narrate(system, user):
            return ("随便聊聊。", "")

        loop = self.make_loop({"route_llm": route_llm, "narrate_llm": narrate})
        with mock.patch.object(llm_client, "usage_mark", side_effect=_boom):
            out = loop.handle(sid, "你好", EventStream(), None)
        record = self.recorder.by_session(sid)[0]
        self.assertFalse(record["complete"])
        self.assertEqual(record["segments"]["route"], {"requests": 1, "tokens": 0})
        self.assertEqual(record["segments"]["narration"], {"requests": 1, "tokens": 0})
        self.assertEqual(out["cost"], {"requests": 2, "tokens": 0})

    def test_concurrent_turns_do_not_cross_account(self):
        """两个线程各跑一个回合（时间重叠）→ 各段归属正确，不互相串账。"""
        sid_a = self.sessions.create_session("并发会话 A")
        sid_b = self.sessions.create_session("并发会话 B")
        a_first = threading.Event()     # A 已记录第一笔
        b_recorded = threading.Event()  # B 已记录自己的全部用量

        def route_llm(system, user):
            if "甲" in user:
                llm_client.record_usage(1, 100)
                a_first.set()
                self.assertTrue(b_recorded.wait(timeout=10), "B 线程未按时完成记录")
                llm_client.record_usage(1, 100)
                return ({"action": "chitchat", "reply": "甲回答。"}, "")
            self.assertTrue(a_first.wait(timeout=10), "A 线程未按时开始记录")
            llm_client.record_usage(3, 300)   # 与 A 的第二笔交错（全局口径会串账）
            b_recorded.set()
            return ({"action": "chitchat", "reply": "乙回答。"}, "")

        loop = self.make_loop({"route_llm": route_llm,
                               "narrate_llm": stub_narrate("不该被调用")})
        results = {}
        errors = []

        def _run(sid):
            try:
                llm_client.usage_reset()
                results[sid] = loop.handle(sid, "甲" if sid == sid_a else "乙",
                                           EventStream(), None)
            except Exception as exc:  # noqa: BLE001  线程内异常要能在主线程断言
                errors.append(exc)
                a_first.set()
                b_recorded.set()

        threads = [threading.Thread(target=_run, args=(sid,)) for sid in (sid_a, sid_b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertEqual(len(self.recorder.calls), 2)

        rec_a = self.recorder.by_session(sid_a)[0]
        rec_b = self.recorder.by_session(sid_b)[0]
        # 线程本地累积器：A 只看到自己的 (2,200)，B 只看到自己的 (3,300)
        self.assertEqual(rec_a["segments"]["route"], {"requests": 2, "tokens": 200})
        self.assertEqual(rec_b["segments"]["route"], {"requests": 3, "tokens": 300})
        self.assertEqual(rec_a["segments"]["tool"], {"requests": 0, "tokens": 0})
        self.assertEqual(rec_b["segments"]["tool"], {"requests": 0, "tokens": 0})
        self.assertEqual(results[sid_a]["cost"], {"requests": 2, "tokens": 200})
        self.assertEqual(results[sid_b]["cost"], {"requests": 3, "tokens": 300})

    def test_missing_store_cost_api_is_skipped_not_fatal(self):
        """会话库没有 record_turn_cost（旧库/旧替身）→ 跳过落库，回合照常返回。"""
        db = Path(self.tmp.name) / "plain.db"

        class _NoCostSessionStore(SessionStore):
            record_turn_cost = None

        sess = _NoCostSessionStore(db)
        self.addCleanup(sess.close)
        loop = self.make_loop({"route_llm": stub_route({"action": "chitchat", "reply": "嗯。"})},
                              sessions=sess)
        plain_sid = sess.create_session("plain")
        out = loop.handle(plain_sid, "你好", EventStream(), None)
        self.assertEqual(out["reply"], "嗯。")
        self.assertFalse(hasattr(loop_mod, "_usage_now"))   # 全局快照口径已移除

    def test_real_session_store_turn_costs_summarized(self):
        """与数据层真实接口对拍：record_turn_cost 落库的段与 session_cost 汇总一致。"""
        store = SessionStore(Path(self.tmp.name) / "real_cost.db")
        self.addCleanup(store.close)
        sid = store.create_session("真实成本接口会话")
        loop = self.make_loop({"route_llm": stub_route({"action": "chitchat", "reply": "嗯。"})},
                              sessions=store)
        out = loop.handle(sid, "你好", EventStream(), None)
        cost = store.session_cost(sid)
        self.assertTrue(cost["complete"])
        self.assertFalse(cost["legacy"])
        self.assertEqual(len(cost["turns"]), 1)
        self.assertEqual(set(cost["turns"][0]["segments"]),
                         {"route", "tool", "narration", "summary"})
        self.assertEqual(cost["requests"], out["cost"]["requests"])
        self.assertEqual(cost["tokens"], out["cost"]["tokens"])


# ===========================================================================
# 4. BUG-19：compute_heat 零 LLM 快车道
# ===========================================================================

class TestComputeHeatZeroLLM(AssistantFixBase):
    def setUp(self) -> None:
        super().setUp()
        self.recorder = _TurnCostRecorder()
        self.sessions.record_turn_cost = self.recorder

    def _loop(self, *, force_summary=False):
        route = stub_route({"action": "chitchat", "reply": "占位"})
        narrate = stub_narrate("不该被调用的叙述")
        summarize = stub_summarize("不该被调用的摘要")
        services = {"route_llm": route, "narrate_llm": narrate, "summarize_llm": summarize,
                    "heat_formula": stub_heat_formula}
        if force_summary:
            self.rules = dict(self.rules, summary_model={"trigger_messages": 1})
        return (self.make_loop(services), route, narrate, summarize)

    def test_action_channel_turn_is_zero_llm_and_consistent(self):
        """结构化 compute_heat：不进 _narrate/摘要，整轮 0 调用，卡片/digest/回复一致。"""
        loop, route, narrate, summarize = self._loop(force_summary=True)
        sid = self.sessions.create_session("热度快车道")
        # 造出"本会触发摘要"的会话长度（trigger_messages=1），验证快车道也不调摘要
        self.sessions.add_message(sid, "user", "早先的问题")
        self.sessions.add_message(sid, "assistant", "早先的回答")
        self.sessions.add_message(sid, "user", "又一个问题")

        mark = llm_client.usage_mark()
        stream = EventStream()
        out = loop.handle(sid, "算一下 x=100 y=1000 z=10 的关注度", stream, None,
                          action={"name": "compute_heat",
                                  "args": {"x": 100, "y": 1000, "z": 10}})
        delta = llm_client.usage_since(mark)
        events = self.events_of(stream)
        names = [e["event"] for e in events]

        # ① 零 LLM：路由/叙述/摘要一次都没调，线程用量零增量
        self.assertEqual(route.calls, [])
        self.assertEqual(narrate.calls, [])
        self.assertEqual(summarize.calls, [])
        self.assertEqual(delta, {"requests": 0, "tokens": 0})
        self.assertEqual(out["cost"], {"requests": 0, "tokens": 0})
        done = next(e for e in events if e["event"] == "done")
        self.assertEqual(done["cost"], {"requests": 0, "tokens": 0})
        # 分段账也全零且计量完整
        record = self.recorder.by_session(sid)[0]
        self.assertTrue(record["complete"])
        self.assertEqual({k: v for k, v in record["segments"].items()},
                         {k: {"requests": 0, "tokens": 0}
                          for k in ("route", "tool", "narration", "summary")})

        # ② 卡片依旧在叙述之前，回复/卡片/digest 口径一致
        self.assertIn("card", names)
        self.assertIn("narrative", names)
        self.assertLess(names.index("card"), names.index("narrative"))
        card = out["card"]
        self.assertEqual(card["card_type"] if "card_type" in card else "heat", "heat")
        reply = out["reply"]
        self.assertTrue(reply)
        for expected in ("大模型不参与", "公式依据", card["as_of"],
                         f"x={card['x']:g}", f"y={card['y']:g}", f"z={card['z']:g}",
                         f"{card['score']:.2f}"):
            self.assertIn(expected, reply, f"本地回复缺少同源字段: {expected}")
        self.assertEqual(card["x"], 100.0)
        self.assertEqual(card["y"], 1000.0)
        self.assertEqual(card["z"], 10.0)

    def test_routed_compute_heat_also_skips_narration(self):
        """自然语言路由到 compute_heat 同样走本地模板：叙述模型零调用。"""
        route = stub_route({"action": "compute_heat", "x": 5, "y": 100, "z": 10})
        narrate = stub_narrate("不该被调用的叙述")
        loop = self.make_loop({"route_llm": route, "narrate_llm": narrate,
                               "heat_formula": stub_heat_formula})
        sid = self.sessions.create_session("热度路由")
        stream = EventStream()
        out = loop.handle(sid, "用 5/100/10 算一下热度", stream, None)
        self.assertEqual(narrate.calls, [])
        self.assertEqual(out["action"], "compute_heat")
        self.assertIn("大模型不参与", out["reply"])
        self.assertIsNotNone(out["card"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
