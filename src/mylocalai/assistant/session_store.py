# -*- coding: utf-8 -*-
"""会话域三表读写（sessions / messages / tool_runs，M2）。

与档案域同库（单文件 SQLite + WAL）。会话上下文的裁剪/摘要在 context.py 做，
本模块只做忠实的表读写；所有 JSON 参数落库前 dumps、读出后 loads。
"""

from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Optional

from mylocalai.core.privacy import PrivacyPreferences, current_preferences
from mylocalai.dossier.store import _expiry, connect, default_db_path

__all__ = ["SessionStore", "derive_session_title", "COST_SEGMENTS"]

VALID_ROLES = ("user", "assistant", "system_note")
VALID_KINDS = ("text", "card", "tool_event", "refusal")
#: record_turn_cost 的约定段名（route/tool/narration/summary；未知段名也接受并原样
#: 记录——记账宁可多记一个可诊断的段名，也不丢成本）。
COST_SEGMENTS = ("route", "tool", "narration", "summary")


def _now() -> str:
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec="seconds")


def derive_session_title(text: Any, limit: int = 24) -> str:
    """从首条用户消息推导会话标题（web /api/chat 与 MCP assistant_chat 同源）。

    2026-11-19 数据事故：四条历史会话（id 4/5/9/10）的标题在用户消息落库前被
    mangling 成字面 "?"（每个非 ASCII 字符一个 "?"），列表里躺着几串无法自愈的
    乱码标题。今天的管道不再复现该事故，但两个调用点（web app.py 的
    create_session 与 MCP mcp_server.py 的 create_session）曾各写一份
    ``text[:24]``——口径不收口就会再次分叉，所以收口到这同一个纯函数。

    乱码防护：标题里 '?' 占比达到一半即视为 mangling 产物，返回空串。
    **空串 ≠ 无标题**：create_session("") 仍是"建一个没有标题的会话"（原语义
    不变），前端把空标题显示成「（未命名会话）」，用户可经
    PUT /api/sessions/{id}/title 自助改名——而不是把乱码标题写进列表。

    另一种返回空串的情形：输入本身为空/全空白（没东西可当标题）。
    """
    title = str(text or "").strip()[:limit]
    if title and title.count("?") * 2 >= len(title):
        return ""
    return title


class SessionStore:
    """会话域三表 + 每轮成本明细（turn_costs）。

    隐私新鲜度（N3 / BUG-06）：`privacy=` 是调用方显式注入的快照或测试替身；
    **未传时每个写决策点现取 `current_preferences()`**（隐私 PUT 后下一笔写入
    即生效，不用重启/重建 store）。`persist_input=` 仍是显式测试开关，优先级最高。
    """

    def __init__(self, db_path: Optional[object] = None,
                 privacy: Optional[PrivacyPreferences] = None,
                 persist_input: Optional[bool] = None) -> None:
        self._conn = connect(db_path if db_path is not None else default_db_path())
        self._privacy_override = privacy
        self._persist_input_override = persist_input
        self._lock = threading.RLock()
        from mylocalai.dossier.store import migrate
        with self._lock:
            migrate(self._conn)   # 幂等：确保会话域表存在

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _current_privacy(self) -> PrivacyPreferences:
        """写决策点的偏好现取（显式注入优先；否则按文件签名刷新）。"""
        return self._privacy_override if self._privacy_override is not None \
            else current_preferences()

    def _can_persist_input(self, prefs: Optional[PrivacyPreferences] = None) -> bool:
        if self._persist_input_override is not None:
            return bool(self._persist_input_override)
        return (prefs if prefs is not None else self._current_privacy()).raw_input_allowed()

    def _can_persist_result(self, prefs: Optional[PrivacyPreferences] = None) -> bool:
        return (prefs if prefs is not None else self._current_privacy()).result_allowed()

    # ---- sessions ----

    def create_session(self, title: str = "", profile_id: Optional[int] = None) -> int:
        prefs = self._current_privacy()
        now = _now()
        persisted_title = str(title or "") if self._can_persist_input(prefs) else ""
        raw_expiry = (_expiry(prefs.retention_days("raw_input"))
                      if persisted_title else None)
        if profile_id is None:
            # 未显式指定 → 归当前激活的档案工作区（v6 多 Profile 分家）。
            from mylocalai.dossier.profiles import active_profile_id
            with self._lock:
                profile_id = active_profile_id(self._conn)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO sessions (title, created_at, updated_at, raw_input_expires_at,"
                " profile_id) VALUES (?, ?, ?, ?, ?)",
                (persisted_title, now, now, raw_expiry,
                 int(profile_id) if profile_id is not None else None))
            return int(cur.lastrowid)

    def get_session(self, session_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id = ?",
                                     (session_id,)).fetchone()
        return dict(row) if row else None

    def session_profile(self, session_id: int) -> Dict[str, Any]:
        """会话归属的档案工作区（{profile_id, role, display_name, key}）；查不到返空 dict。

        role 供助手按角色呈现卡片（layperson 简化结论卡）；display_name/key 供
        左栏显示"这个会话属于哪个工作区"。LEFT JOIN：v6 之前建的会话也有 profile_id
        （迁移已回填），这里是双保险。
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT s.profile_id AS profile_id, p.role AS role,"
                " p.display_name AS display_name, p.key AS key"
                " FROM sessions s LEFT JOIN profiles p ON p.id = s.profile_id"
                " WHERE s.id = ?", (int(session_id),)).fetchone()
        if not row:
            return {}
        return {"profile_id": (int(row["profile_id"]) if row["profile_id"] is not None else None),
                "role": str(row["role"] or ""),
                "display_name": str(row["display_name"] or ""),
                "key": str(row["key"] or "")}

    def list_sessions(self, include_archived: bool = False, limit: int = 50,
                      profile_id: Optional[int] = None) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM sessions"
        args: List[Any] = []
        where: List[str] = []
        if not include_archived:
            where.append("archived = 0")
        if profile_id is not None:
            where.append("profile_id = ?")
            args.append(int(profile_id))
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def rename_session(self, session_id: int, title: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                               (str(title or ""), _now(), session_id))

    def set_archived(self, session_id: int, archived: bool) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE sessions SET archived = ?, updated_at = ? WHERE id = ?",
                               (1 if archived else 0, _now(), session_id))

    def touch_session(self, session_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?",
                               (_now(), session_id))

    # ---- messages ----

    def add_message(self, session_id: int, role: str, content: str, kind: str = "text",
                    tool_run_id: Optional[int] = None) -> int:
        assert role in VALID_ROLES, f"role 非法: {role}"
        assert kind in VALID_KINDS, f"kind 非法: {kind}"
        prefs = self._current_privacy()
        if kind == "tool_event":
            category = "operational"
            allowed = True
        else:
            category = "raw_input" if role == "user" or role == "system_note" else "results"
            allowed = self._can_persist_input(prefs) if category == "raw_input" \
                else self._can_persist_result(prefs)
        persisted = str(content or "") if allowed and category != "operational" else ""
        expires = (_expiry(prefs.retention_days(category))
                   if allowed and category in ("raw_input", "results") else None)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO messages (session_id, role, kind, content, tool_run_id, created_at,"
                " raw_input_expires_at, result_expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, role, kind, persisted, tool_run_id, _now(),
                 expires if category == "raw_input" else None,
                 expires if category == "results" else None))
            self._conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?",
                               (_now(), session_id))
            return int(cur.lastrowid)

    def messages(self, session_id: int, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """会话消息按时间正序；limit 给定时取最近的 N 条（仍按正序返回）。"""
        if limit is not None:
            rows = self._conn.execute(
                "SELECT * FROM (SELECT * FROM messages WHERE session_id = ?"
                " ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                (session_id, max(1, int(limit)))).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,)).fetchall()
        with self._lock:
            return [dict(r) for r in rows]

    # ---- tool_runs ----

    @staticmethod
    def _redact_args(value: Any) -> Any:
        if isinstance(value, dict):
            return {str(key): SessionStore._redact_args(item) for key, item in value.items()}
        if isinstance(value, list):
            return [SessionStore._redact_args(item) for item in value]
        if isinstance(value, str):
            return ""  # tool args may contain raw user text, URLs, or model payloads
        return value

    def start_run(self, session_id: int, tool: str, args: Optional[Dict[str, Any]],
                  *, plan_id: Optional[str] = None, step_id: Optional[str] = None) -> int:
        """登记一次工具运行（v9 起可选带编排计划定位：plan_id/step_id）。

        可选参默认 None：老调用点（loop 既有路径/测试）行为逐位不变；传值时写入
        tool_runs 对应列（编排层 per-step 持久化，workflow.runner.StepRunRecorder 消费）。
        """
        persisted_args = args or {}
        prefs = self._current_privacy()
        can_input = self._can_persist_input(prefs)
        can_result = self._can_persist_result(prefs)
        if not can_input:
            persisted_args = self._redact_args(persisted_args)
        raw_expiry = (_expiry(prefs.retention_days("raw_input")) if can_input else None)
        result_expiry = (_expiry(prefs.retention_days("results")) if can_result else None)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO tool_runs (session_id, tool, args, status, created_at,"
                " input_expires_at, result_expires_at, plan_id, step_id)"
                " VALUES (?, ?, ?, 'running', ?, ?, ?, ?, ?)",
                (session_id, str(tool or ""), json.dumps(persisted_args, ensure_ascii=False), _now(),
                 raw_expiry, result_expiry,
                 str(plan_id) if plan_id else None, str(step_id) if step_id else None))
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, degraded: bool = False,
                   duration_s: float = 0.0, requests: int = 0, tokens: int = 0,
                   dossier_id: Optional[int] = None,
                   *, execution_status: Optional[str] = None,
                   task_status: Optional[str] = None) -> None:
        """收尾一次工具运行（v9 起可选带执行轴/任务轴两轴状态，规格 §3.3 分轴记录）。

        execution_status/task_status 与 dossier_id 同走 COALESCE 语义：不传（老调用点）
        保留已有值，传值才覆盖——重复 finish 不会把两轴抹回 NULL。
        """
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE tool_runs SET status = ?, degraded = ?, duration_s = ?, requests = ?,"
                " tokens = ?, dossier_id = COALESCE(?, dossier_id),"
                " execution_status = COALESCE(?, execution_status),"
                " task_status = COALESCE(?, task_status) WHERE id = ?",
                (str(status or ""), 1 if degraded else 0, float(duration_s), int(requests),
                 int(tokens), dossier_id, execution_status, task_status, run_id))

    def get_run(self, run_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tool_runs WHERE id = ?", (run_id,)).fetchone()
        d = dict(row) if row else None
        if d:
            d["args"] = json.loads(d.get("args") or "{}")
        return d

    def runs_for_session(self, session_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tool_runs WHERE session_id = ? ORDER BY id",
                (session_id,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["args"] = json.loads(d.get("args") or "{}")
            d["degraded"] = bool(d["degraded"])
            out.append(d)
        return out

    # ---- 每轮成本明细（修复契约第 4 节：route/tool/narration/summary 分段落库） ----

    @staticmethod
    def _non_negative_int(value: Any, field: str) -> int:
        if isinstance(value, bool) or value is None:
            return 0 if value is None else int(value)
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field} 必须是非负整数") from exc
        return max(0, number)

    @classmethod
    def _normalize_cost_segments(cls, segments: Any) -> Dict[str, Dict[str, int]]:
        """segments 归一：{段名: {"requests": int, "tokens": int}}；坏形状 ValueError。"""
        if segments is None:
            return {}
        if not isinstance(segments, dict):
            raise ValueError("segments 必须是 {段名: {requests, tokens}} 对象")
        normalized: Dict[str, Dict[str, int]] = {}
        for raw_name, raw_value in segments.items():
            name = str(raw_name or "").strip()
            if not name:
                continue
            if not isinstance(raw_value, dict):
                raise ValueError(f"segments.{name} 必须是 {{requests, tokens}} 对象")
            normalized[name] = {
                "requests": cls._non_negative_int(raw_value.get("requests", 0),
                                                  f"segments.{name}.requests"),
                "tokens": cls._non_negative_int(raw_value.get("tokens", 0),
                                                f"segments.{name}.tokens"),
            }
        return normalized

    def record_turn_cost(self, session_id: int, turn_id: Any, segments: Any,
                         complete: bool = True) -> None:
        """落一轮成本明细（幂等 upsert：同 session+turn 覆盖，不新增行）。

        segments 形如 {"route": {"requests": 1, "tokens": 120},
        "tool": {"requests": 2, "tokens": 300}, ...}（route/tool/narration/summary
        是约定段名，其他段名也原样保留）。requests/tokens 由各段求和得出，调用方
        不用另传；`complete=False` 表示该轮有计量盲区（如 LangChain 工具轮不计数）。
        """
        sid = int(session_id)
        normalized = self._normalize_cost_segments(segments)
        requests = sum(seg["requests"] for seg in normalized.values())
        tokens = sum(seg["tokens"] for seg in normalized.values())
        now = _now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO turn_costs (session_id, turn_id, segments, requests, tokens,"
                " complete, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(session_id, turn_id) DO UPDATE SET"
                " segments = excluded.segments, requests = excluded.requests,"
                " tokens = excluded.tokens, complete = excluded.complete,"
                " updated_at = excluded.updated_at",
                (sid, str(turn_id or ""), json.dumps(normalized, ensure_ascii=False),
                 requests, tokens, 1 if complete else 0, now, now))
            self._conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, sid))

    def session_cost(self, session_id: int) -> Dict[str, Any]:
        """会话成本汇总：{requests, tokens, complete, turns[, legacy...]}。

        口径（BUG-07/20/21、N10）：
          - requests/tokens 只加总 turn_costs 里**按轮记录**的真实值，不按字数估算；
          - complete = 所有轮都 complete（有计量盲区即 false）；
          - 旧数据（本表为空、成本只存在于 tool_runs）标 `legacy=True` 且
            `complete=False`，`legacy_tool_runs` 只报出旧口径数、**不并入**汇总
            （不补造/不冒充新口径）。
        """
        sid = int(session_id)
        with self._lock:
            rows = [dict(r) for r in self._conn.execute(
                "SELECT * FROM turn_costs WHERE session_id = ? ORDER BY id", (sid,))]
            legacy_row = self._conn.execute(
                "SELECT COALESCE(SUM(requests), 0) AS requests,"
                " COALESCE(SUM(tokens), 0) AS tokens"
                " FROM tool_runs WHERE session_id = ? AND (requests != 0 OR tokens != 0)",
                (sid,)).fetchone()
        turns: List[Dict[str, Any]] = []
        total_requests = total_tokens = 0
        for row in rows:
            try:
                segments = json.loads(row.get("segments") or "{}")
            except (TypeError, ValueError):
                segments = {}
            if not isinstance(segments, dict):
                segments = {}
            requests = int(row.get("requests") or 0)
            tokens = int(row.get("tokens") or 0)
            total_requests += requests
            total_tokens += tokens
            turns.append({"turn_id": str(row.get("turn_id") or ""),
                          "segments": segments,
                          "requests": requests,
                          "tokens": tokens,
                          "complete": bool(row.get("complete"))})
        legacy_requests = int(legacy_row["requests"] or 0) if legacy_row else 0
        legacy_tokens = int(legacy_row["tokens"] or 0) if legacy_row else 0
        # 旧口径判定：没有任何按轮明细、但 tool_runs 里已有成本 → 只可能是修复前的数据。
        legacy = not turns and (legacy_requests > 0 or legacy_tokens > 0)
        complete = all(turn["complete"] for turn in turns) and not legacy
        result: Dict[str, Any] = {
            "requests": total_requests,
            "tokens": total_tokens,
            "complete": complete,
            "turns": turns,
            "legacy": legacy,
            "legacy_tool_runs": {"requests": legacy_requests, "tokens": legacy_tokens},
        }
        if legacy:
            result["legacy_note"] = ("旧口径：该会话成本只记录在 tool_runs（未按轮拆分），"
                                     "标记为不完整；汇总不补造数字")
        return result

