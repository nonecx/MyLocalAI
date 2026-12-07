# -*- coding: utf-8 -*-
"""领域监测订阅存储（专业用户 B · 阶段 3，schema v8）。

与 BatchStore/SessionStore 同模式：独立连接 + migrate 幂等。订阅归档案工作区
（v6 profile_id 分家），监测证据落订阅专属档案（dossiers.input_kind='topic'），
每轮运行一行 subscription_runs（new_count 与 URL 差集在 summary JSON 里）。
"""

from __future__ import annotations

import json
import threading
from typing import Any, Dict, List, Optional

from mylocalai.dossier.store import _now, connect, default_db_path, migrate

__all__ = ["SubscriptionStore", "MIN_FREQUENCY_S", "MAX_DOMAINS"]

MIN_FREQUENCY_S = 300          # 频率下限 5 分钟（防把搜索引擎打爆）
MAX_DOMAINS = 3                # 每轮 site: 查询变体上限（检索层同口径）
MAX_TOPIC = 200
MAX_KEYWORDS = 10
MAX_KEYWORD = 50
VALID_RUN_STATUS = ("running", "ok", "partial", "blocked", "error")


def _dump(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False)


def _load(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _first_run_at(created_at: str, frequency_s: Any) -> str:
    """首跑时间 = 创建时间 + frequency_s（BUG-08；不做"创建即到期"）。

    以 created_at 为基准计算（而不是各自取 now），保证两列严格相差 frequency_s；
    频率非法时退回创建时间（调用方另有 400 校验，store 层不抛）。
    """
    from datetime import datetime, timedelta
    try:
        seconds = int(frequency_s)
    except (TypeError, ValueError):
        return str(created_at)
    if seconds <= 0:
        return str(created_at)
    try:
        base = datetime.fromisoformat(str(created_at))
    except (TypeError, ValueError):
        base = datetime.now().astimezone()
    return (base + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _row_to_sub(row: Any) -> Dict[str, Any]:
    out = dict(row)
    out["keywords"] = _load(out.get("keywords"), [])
    out["domains"] = _load(out.get("domains"), [])
    out["enabled"] = bool(out.get("enabled"))
    return out


class SubscriptionStore:
    """订阅域读写门面（subscriptions + subscription_runs；线程安全：RLock + WAL）。"""

    def __init__(self, db_path: Optional[object] = None) -> None:
        self._conn = connect(db_path if db_path is not None else default_db_path())
        self._lock = threading.RLock()
        with self._lock:
            migrate(self._conn)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def active_profile_id(self) -> int:
        from mylocalai.dossier.profiles import active_profile_id
        try:
            with self._lock:
                return active_profile_id(self._conn)
        except Exception:  # noqa: BLE001
            return 0

    # ---- 订阅 ----

    def create_subscription(self, topic: str, keywords: List[str], domains: List[str],
                            frequency_s: int, profile_id: Optional[int] = None,
                            dossier_id: Optional[int] = None) -> int:
        topic = str(topic or "").strip()
        if not topic:
            raise ValueError("监测主题不能为空")
        if len(topic) > MAX_TOPIC:
            raise ValueError(f"监测主题过长（最多 {MAX_TOPIC} 字）")
        if profile_id is None:
            profile_id = self.active_profile_id() or None
        now = _now()
        # BUG-08（计划第五节决策 1 / 契约 §8）：新建订阅的首跑时间 =
        # 创建时间 + frequency_s，不再"创建即到期"（避免刚建好就被调度线程跑掉）。
        first_run = _first_run_at(now, frequency_s)
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO subscriptions (profile_id, topic, keywords, domains,"
                " frequency_s, enabled, dossier_id, next_run_at, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
                (int(profile_id) if profile_id is not None else None, topic,
                 _dump(list(keywords or [])), _dump(list(domains or [])[:MAX_DOMAINS]),
                 int(frequency_s),
                 int(dossier_id) if dossier_id is not None else None,
                 first_run, now, now))
            return int(cur.lastrowid)

    def get_subscription(self, sub_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM subscriptions WHERE id = ?",
                                     (int(sub_id),)).fetchone()
        return _row_to_sub(row) if row else None

    def list_subscriptions(self, profile_id: Optional[int] = None,
                           limit: int = 100) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM subscriptions"
        args: List[Any] = []
        if profile_id is not None:
            sql += " WHERE profile_id = ?"
            args.append(int(profile_id))
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._lock:
            return [_row_to_sub(r) for r in self._conn.execute(sql, args)]

    def update_subscription(self, sub_id: int, **fields: Any) -> Dict[str, Any]:
        """更新订阅（topic/keywords/domains/frequency_s/enabled）；返回更新后的行。"""
        allowed = {"topic", "keywords", "domains", "frequency_s", "enabled",
                   "next_run_at", "last_run_at", "last_status", "paused_reason",
                   "dossier_id"}
        sets, args = [], []
        for key, value in fields.items():
            if key not in allowed:
                raise KeyError(f"不允许更新的字段: {key}")
            if key in ("keywords", "domains"):
                value = _dump(list(value or [])[:MAX_DOMAINS if key == "domains"
                                               else MAX_KEYWORDS])
            elif key == "enabled":
                value = 1 if value else 0
            elif key == "frequency_s":
                value = int(value)
            sets.append(f"{key} = ?")
            args.append(value)
        if not sets:
            row = self.get_subscription(int(sub_id))
            if row is None:
                raise ValueError(f"订阅不存在: {sub_id}")
            return row
        sets.append("updated_at = ?")
        args.append(_now())
        args.append(int(sub_id))
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE subscriptions SET {', '.join(sets)} WHERE id = ?", args)
        row = self.get_subscription(int(sub_id))
        if row is None:
            raise ValueError(f"订阅不存在: {sub_id}")
        return row

    def delete_subscription(self, sub_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM subscriptions WHERE id = ?", (int(sub_id),))

    def mark_running(self, sub_id: int) -> None:
        """起跑即置 last_status='running'（R2 竞态修复，最小写：只动这一个字段）。

        前端以 last_status ∈ {ok,error,blocked,partial} 判完成；run-now/调度起跑
        若不先写 running，首轮轮询会把上一轮的旧终态误读为"已完成"。终态仍由
        各收尾分支照常写，这里不碰 enabled/next_run_at/paused_reason。
        """
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE subscriptions SET last_status = 'running', updated_at = ?"
                " WHERE id = ?", (_now(), int(sub_id)))

    def due_subscriptions(self, now: str, limit: int = 5) -> List[Dict[str, Any]]:
        """到期订阅：enabled 且 next_run_at <= now（ISO 字符串可比，同库同源时戳）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM subscriptions WHERE enabled = 1 AND next_run_at IS NOT NULL"
                " AND next_run_at <= ? ORDER BY next_run_at ASC, id ASC LIMIT ?",
                (str(now), max(1, int(limit)))).fetchall()
        return [_row_to_sub(r) for r in rows]

    def subscription_profile_id(self, sub_id: int) -> Optional[int]:
        with self._lock:
            row = self._conn.execute("SELECT profile_id FROM subscriptions WHERE id = ?",
                                     (int(sub_id),)).fetchone()
        return int(row["profile_id"]) if row and row["profile_id"] is not None else None

    # ---- 运行记录 ----

    def start_run(self, sub_id: int, started_at: Optional[str] = None) -> int:
        """开一轮运行记录；返回 run_id。

        started_at（可选，P2-10）：**实际触发时刻**（run-now 请求到达 / 调度 tick
        开始）由调用方传入；缺省取当前时刻（直接调用路径与旧行为一致）。
        created_at 记本轮记录真正落库的时刻——两者语义分开，不再混用同一时间戳。
        """
        now = _now()
        started = str(started_at).strip() if started_at else ""
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO subscription_runs (subscription_id, started_at, status,"
                " created_at) VALUES (?, ?, 'running', ?)",
                (int(sub_id), started or now, now))
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, status: str, *, results_count: int = 0,
                   new_count: int = 0, summary: Optional[Dict[str, Any]] = None,
                   error: str = "") -> None:
        if status not in VALID_RUN_STATUS:
            raise ValueError(f"run status 非法: {status}")
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE subscription_runs SET finished_at = ?, status = ?,"
                " results_count = ?, new_count = ?, summary = ?, error = ? WHERE id = ?",
                (_now(), status, int(results_count), int(new_count),
                 _dump(summary or {}), str(error or "")[:500], int(run_id)))

    def runs(self, sub_id: int, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM subscription_runs WHERE subscription_id = ?"
                " ORDER BY id DESC LIMIT ?", (int(sub_id), max(1, int(limit)))).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["summary"] = _load(d.get("summary"), {})
            out.append(d)
        return out
