# -*- coding: utf-8 -*-
"""巡检调度器（platform/scheduler.py）：后台线程按间隔自动巡检。

两种通道（计划决策 3）：
  - **web 内置**：服务启动时 start()（规则 enabled=false 时是空操作，不巡检）；
  - **CLI 一次性**：`python -m mylocalai.platform --once`（可挂 Windows 计划任务），
    不经本模块，直接跑 PlatformRunner.scan()。

设计约束：
  - daemon 线程：进程退出不被拖住；停机经 stop() 协作取消（在跑的扫描以
    partial/cancelled 收尾，已完成条目保留）；
  - **单飞**：调度循环与手动触发（web POST /api/platform/scan）互斥，同一时刻
    只有一个扫描在跑（_scan_lock）；手动触发在**起线程前**原子占位
    （_scan_lock.acquire(blocking=False)），重复/并发触发稳定返回 started=false
    （BUG-11：不再有 check-then-start 窗口）；
  - 规则**每轮重读**：间隔、开关改了下次循环即生效，无需重启服务；
  - **enabled 每轮扫描前重读**（BUG-10）：自动开关关闭后不再进入 _run_scan，
    跨一个 interval 扫描数不增；重新开启后按下一次检查恢复；
  - 自动开关只控制后台循环，手动触发在关闭时仍可用（外发仍受 runner 的实时
    授权门约束）；
  - 启动即跑一次（服务重启后补看"停机期间"的变化），之后按间隔；
  - 巡检异常永不逃出线程：全部收进 _last_scan（status=failed）。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional

from mylocalai.platform.runner import PlatformRunner
from mylocalai.platform.rules import load_rules

__all__ = ["PlatformScheduler"]

#: stop() 等待循环线程退出的最长时间（秒）。扫描本身可能还在跑（协作取消中），
#: 不等它——线程是 daemon，且取消后它自己会收尾。
_JOIN_TIMEOUT_S = 10.0

#: 间隔下限（秒）：防配置写个 0 把 CPU 打满。
_MIN_INTERVAL_S = 10

#: 进度快照只保留已知字段（全部为 JSON 可序列化标量），不把任意对象放进状态响应。
_PROGRESS_KEYS = ("stage", "label", "detail", "percent", "query", "query_index",
                  "query_total", "candidate_index", "candidate_total")


def _interval_of(rules: Dict[str, Any]) -> int:
    """规则间隔 → 实际间隔（秒）。None/坏值退 900；0 是显式值（由下限兜底）——
    不用 `x or 900`：那会把显式的 0 偷偷换成默认值。"""
    try:
        raw = rules.get("scan_interval_s")
        value = int(raw) if raw is not None else 900
    except (TypeError, ValueError):
        value = 900
    return max(_MIN_INTERVAL_S, value)


class PlatformScheduler:
    """后台巡检调度门面。runner 可注入（测试换 stub）。"""

    def __init__(self, runner: Optional[PlatformRunner] = None,
                 rules_loader: Optional[Callable[[], tuple]] = None) -> None:
        self.runner = runner or PlatformRunner()
        self._rules_loader = rules_loader or load_rules
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._scan_lock = threading.Lock()
        self._last_scan: Optional[Dict[str, Any]] = None
        self._last_error = ""
        # 运行中进度快照：runner 线程写、status()/web 线程读，统一由 _progress_lock 保护。
        self._progress_lock = threading.Lock()
        self._progress: Optional[Dict[str, Any]] = None
        self._progress_started_at: Optional[float] = None

    # ---- 生命周期 ----

    def start(self) -> bool:
        """启动调度循环。规则 enabled=false → 空操作返回 False（默认不打扰）。"""
        rules, _ = self._rules_loader()
        if not rules.get("enabled"):
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        thread = threading.Thread(target=self._loop, name="platform-scheduler",
                                  daemon=True)
        self._thread = thread
        thread.start()
        return True

    def stop(self, timeout: float = _JOIN_TIMEOUT_S) -> bool:
        """请求停止并等待循环线程退出。返回 True 表示已干净停止。"""
        self._stop_event.set()          # 同时是在跑扫描的取消信号
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)
        return not (thread is not None and thread.is_alive())

    # ---- 手动触发（web POST /api/platform/scan 用）----

    def trigger_async(self, queries: Optional[List[str]] = None,
                      query_ids: Optional[List[int]] = None,
                      unlimited_deep_verify: bool = False) -> bool:
        """后台线程跑一次扫描。已有扫描在跑/已占位 → False（单飞，不排队不叠加）。

        BUG-11：在起线程**之前**用 ``_scan_lock.acquire(blocking=False)`` 原子占位，
        线程由 ``_trigger_worker`` 在 finally 里释放——不再有"先 locked() 判断、
        线程到 _run_scan 才拿锁"的窗口，重复/并发触发稳定只有一个 started=true。
        自动开关关闭时本入口不受影响（手动巡检仍可用，外发受 runner 实时授权门约束）。
        """
        if not self._scan_lock.acquire(blocking=False):
            return False
        # 占位成功后立即发布初始进度：首个 /status 不会只有 scan_in_progress 没 progress。
        self._begin_progress(force=True)
        thread = threading.Thread(target=self._trigger_worker,
                                  args=(queries, query_ids,
                                        bool(unlimited_deep_verify)),
                                  name="platform-scan-manual", daemon=True)
        try:
            thread.start()
        except Exception:  # noqa: BLE001  起线程失败：归还占位，不假报已启动
            self._clear_progress()
            self._scan_lock.release()
            raise
        return True

    # ---- 状态 ----

    def status(self) -> Dict[str, Any]:
        """调度器状态快照（web /api/platform/status 用）。last_scan 只带摘要，
        条目清单走 /api/platform/feed——状态响应不背全量数据。"""
        rules, warnings = self._rules_loader()
        last = self._last_scan or {}
        last_summary: Dict[str, Any] = {}
        if last:
            last_summary = {
                "scan_id": last.get("scan_id"),
                "status": last.get("status"),
                "counters": last.get("counters") or {},
                "error": last.get("error", ""),
                "warnings": (last.get("warnings") or [])[:5],
                "queries": [{"query": q.get("query"), "e": q.get("e"),
                             "candidates": q.get("candidates")}
                            for q in (last.get("queries") or [])[:5]],
            }
            # 报告摘要（runner._build_report 挂的）：只带 title 与 llm_status
            # 两个标量，payload 走 /api/platform/reports——与"状态响应不背
            # 全量数据"同口径。无 report 键（早退路径/技能不可用）时不加该键，
            # 前端据此区分"没有报告"与"有报告"。
            report = last.get("report")
            if isinstance(report, dict):
                last_summary["report"] = {
                    "title": str(report.get("title") or ""),
                    "llm_status": str(report.get("llm_status") or ""),
                }
        return {
            "enabled": bool(rules.get("enabled")),
            "interval_s": _interval_of(rules),
            "running": self._thread is not None and self._thread.is_alive(),
            "scan_in_progress": self._scan_lock.locked(),
            "progress": self._progress_view(),
            "last_scan": last_summary,
            "last_error": self._last_error,
            "rule_warnings": warnings,
        }

    # ---- 内部 ----

    def _begin_progress(self, *, force: bool = False) -> None:
        """发布初始进度快照（preparing 0%）。force=True 用于手动触发占位后重置。"""
        with self._progress_lock:
            if force or self._progress is None:
                self._progress_started_at = time.monotonic()
                self._progress = {"stage": "preparing", "label": "准备巡查",
                                  "detail": "正在读取授权与监控话题…", "percent": 0.0}

    def _clear_progress(self) -> None:
        with self._progress_lock:
            self._progress = None
            self._progress_started_at = None

    def _on_progress(self, event: Any) -> None:
        """runner 进度回调：线程安全更新快照；percent 单调不降，异常全部吞掉。"""
        try:
            if not isinstance(event, dict):
                return
            snapshot = {key: event[key] for key in _PROGRESS_KEYS if key in event}
            if not str(snapshot.get("stage") or "").strip():
                return
            with self._progress_lock:
                if self._progress is None:
                    return                      # 扫描已结束：迟到的进度事件不复活旧快照
                prev_raw = self._progress.get("percent", 0.0)
                try:
                    prev = float(prev_raw)
                except (TypeError, ValueError):
                    prev = 0.0
                try:
                    pct = float(snapshot.get("percent", prev))
                except (TypeError, ValueError):
                    pct = prev
                if pct != pct:                  # NaN
                    pct = prev
                snapshot["percent"] = max(0.0, min(100.0, max(prev, pct)))
                snapshot.setdefault("label", str(snapshot["stage"]))
                snapshot.setdefault("detail", "")
                self._progress = snapshot
        except Exception:  # noqa: BLE001  进度只是增益面，绝不拖垮扫描线程
            pass

    def _progress_view(self) -> Optional[Dict[str, Any]]:
        """status 用进度快照：仅扫描进行中返回；elapsed_s 每次按单调钟实时算。"""
        try:
            if not self._scan_lock.locked():
                return None                     # 已结束/未开始：绝不暴露陈旧进行中进度
            with self._progress_lock:
                if self._progress is None:
                    return None
                snapshot = dict(self._progress)
                started_at = self._progress_started_at
            if started_at is not None:
                snapshot["elapsed_s"] = round(max(0.0, time.monotonic() - started_at), 1)
            return snapshot
        except Exception:  # noqa: BLE001  状态查询永不因进度异常失败
            return None

    def _loop(self) -> None:
        """循环体：启动即跑一次，之后每间隔一次；停止/关开关即时响应。

        BUG-10：**每轮扫描前**重读 enabled——自动开关关闭后不再进入 _run_scan
        （跨一个 interval 扫描数不增），只按间隔轮询等待重新开启；重开后按下一次
        检查恢复（无需重启服务）。stop() 用同一个 Event 立即打断等待与在跑扫描。
        """
        while not self._stop_event.is_set():
            rules, _ = self._rules_loader()
            if not rules.get("enabled"):
                # 自动巡检关闭：只等待+轮询，不扫描（手动触发走 trigger_async）。
                if self._stop_event.wait(_interval_of(rules)):
                    return
                continue
            self._run_scan(None)                     # 启动即跑（补看停机期间）
            if self._stop_event.is_set():
                return
            interval = _interval_of(rules)
            if self._stop_event.wait(interval):
                return                               # 等待中收到停止

    def _run_scan(self, queries: Optional[List[str]],
                  query_ids: Optional[List[int]] = None,
                  unlimited_deep_verify: bool = False) -> Dict[str, Any]:
        """带单飞锁跑一次扫描（调度循环用）；任何异常收成 failed 摘要，绝不逃出线程。"""
        with self._scan_lock:
            return self._run_scan_locked(queries, query_ids,
                                         unlimited_deep_verify)

    def _trigger_worker(self, queries: Optional[List[str]],
                        query_ids: Optional[List[int]] = None,
                        unlimited_deep_verify: bool = False) -> None:
        """手动触发线程体：锁已在 trigger_async 起线程前占好，这里只管跑与释放。"""
        try:
            self._run_scan_locked(queries, query_ids, unlimited_deep_verify)
        except BaseException:  # noqa: BLE001  线程内绝不外抛；锁必须归还
            pass
        finally:
            self._scan_lock.release()

    def _run_scan_locked(self, queries: Optional[List[str]],
                         query_ids: Optional[List[int]] = None,
                         unlimited_deep_verify: bool = False) -> Dict[str, Any]:
        """已持锁状态下跑一次扫描；异常收成 failed 摘要（调用方负责持锁语义）。"""
        # 自动循环/直接 _run_scan 也立即有初始进度；手动 trigger_async 已提前占位发布，
        # 这里不重置其开始时间（elapsed_s 从用户触发时刻算起）。
        self._begin_progress()
        try:
            # Keep legacy stubs compatible while forwarding both optional features.
            import inspect
            try:
                params = inspect.signature(self.runner.scan).parameters
                accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD
                                     for p in params.values())
            except (TypeError, ValueError):
                params, accepts_kwargs = {}, False
            kwargs: Dict[str, Any] = {
                "queries": queries,
                "cancel_check": self._stop_event.is_set,
            }
            if query_ids is not None and (accepts_kwargs or "query_ids" in params):
                kwargs["query_ids"] = query_ids
            if accepts_kwargs or "unlimited_deep_verify" in params:
                kwargs["unlimited_deep_verify"] = bool(unlimited_deep_verify)
            # 旧 StubRunner 的 scan 没有 progress_cb：只有它真的接受时才传。
            if accepts_kwargs or "progress_cb" in params:
                kwargs["progress_cb"] = self._on_progress
            summary = self.runner.scan(**kwargs)
        except Exception as exc:  # noqa: BLE001  调度器永不允许因巡检崩掉
            summary = {"scan_id": None, "status": "failed",
                       "counters": {"queries": 0, "candidates": 0, "verified": 0,
                                    "deduped": 0, "degraded": 0},
                       "entries": [], "queries": [],
                       "error": f"scheduler: {type(exc).__name__}: {exc}",
                       "warnings": []}
        finally:
            self._clear_progress()
        self._last_scan = summary
        self._last_error = (summary.get("error") or ""
                            if summary.get("status") == "failed" else "")
        return summary
