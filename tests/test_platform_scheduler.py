# -*- coding: utf-8 -*-
"""巡检调度器与 CLI 测试（P5 + v12 报告透传/CLI 报告段）：启停、单飞、取消传播、
规则热更新、退出码、status 的 last_scan.report 透传、--once 的报告段输出。"""

from __future__ import annotations

import io
import json
import sys
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.platform.__main__ import main as cli_main  # noqa: E402
from mylocalai.platform import scheduler as sched_mod  # noqa: E402
from mylocalai.platform.scheduler import PlatformScheduler  # noqa: E402

OK_SUMMARY = {"scan_id": 1, "status": "completed",
              "counters": {"queries": 1, "candidates": 2, "verified": 1,
                           "deduped": 0, "degraded": 0},
              "entries": [{"title": "某话题", "url": "https://a.example.com/1",
                           "e_score": 44.2, "risk_level": "high",
                           "verdict_label": "疑似谣言", "risk_score": 62}],
              "queries": [], "error": "", "warnings": []}

RULES_ON = ({"enabled": True, "scan_interval_s": 900}, [])
RULES_OFF = ({"enabled": False, "scan_interval_s": 900}, [])
#: 快速循环专用规则（间隔 0 + 把模块下限 Patch 到 0，测试里几毫秒一轮）。
RULES_FAST = ({"enabled": True, "scan_interval_s": 0}, [])


class StubRunner:
    """记录调用的 stub；gate 事件可让 scan 阻塞以测单飞/取消。"""

    def __init__(self, summary=None, gate=None):
        self.summary = summary or OK_SUMMARY
        self.gate = gate
        self.calls = []
        self.query_id_calls = []
        self.cancel_seen = []
        self.unlimited_seen = []

    def scan(self, *, queries=None, query_ids=None, cancel_check=None,
             unlimited_deep_verify=False):
        self.calls.append(queries)
        self.query_id_calls.append(query_ids)
        self.unlimited_seen.append(bool(unlimited_deep_verify))
        if self.gate is not None:
            self.gate.wait(2.0)
        self.cancel_seen.append(bool(cancel_check and cancel_check()))
        return dict(self.summary)


class ProgressRunner:
    """带可控闸门的进度 runner：每阶段发 progress_cb 后阻塞，供测试观察快照。"""

    def __init__(self):
        self.calls = []
        self.emitted = []
        self.collecting_gate = threading.Event()
        self.reporting_gate = threading.Event()

    def scan(self, *, queries=None, query_ids=None, cancel_check=None,
             unlimited_deep_verify=False, progress_cb=None):
        self.calls.append(queries or [])

        def emit(event):
            self.emitted.append(dict(event))
            if progress_cb is not None:
                progress_cb(dict(event))

        emit({"stage": "preparing", "label": "准备巡查",
              "detail": "正在读取授权与监控话题…", "percent": 0.0})
        emit({"stage": "collecting", "label": "采集与初筛",
              "detail": "正在检索第 1/1 个话题「话题」…", "percent": 12.5,
              "query": "话题", "query_index": 1, "query_total": 1})
        self.collecting_gate.wait(3.0)
        emit({"stage": "reporting", "label": "正在生成巡查报告",
              "detail": "模型正在整理本轮叙述、发现与六类分析（最长约 10 分钟）…",
              "percent": 90.0})
        self.reporting_gate.wait(3.0)
        emit({"stage": "finishing", "label": "收尾", "detail": "收尾完成",
              "percent": 100.0})
        return dict(OK_SUMMARY)


class BlockingLegacyRunner:
    """无 progress_cb 的旧式 runner：验证调度器兼容与初始 preparing 占位。"""

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.progress_cb_seen = False

    def scan(self, *, queries=None, cancel_check=None):
        self.started.set()
        self.release.wait(3.0)
        return dict(OK_SUMMARY)


def _wait_for(predicate, timeout=2.0):
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class TestSchedulerLifecycle(unittest.TestCase):
    def test_start_disabled_is_noop(self):
        runner = StubRunner()
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_OFF)
        self.assertFalse(sched.start())
        self.assertFalse(_wait_for(lambda: runner.calls, 0.2))
        status = sched.status()
        self.assertFalse(status["enabled"])
        self.assertFalse(status["running"])

    def test_start_runs_immediately_then_stops_cleanly(self):
        runner = StubRunner()
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        self.assertTrue(sched.start())
        self.assertTrue(_wait_for(lambda: len(runner.calls) >= 1))
        self.assertTrue(sched.stop())
        status = sched.status()
        self.assertFalse(status["running"])
        self.assertEqual(status["last_scan"]["status"], "completed")
        calls_after_stop = len(runner.calls)
        self.assertFalse(_wait_for(lambda: len(runner.calls) > calls_after_stop, 0.3))

    def test_interval_loop_scans_repeatedly(self):
        runner = StubRunner()
        with mock.patch.object(sched_mod, "_MIN_INTERVAL_S", 0):
            sched = PlatformScheduler(runner=runner,
                                      rules_loader=lambda: RULES_FAST)
            sched.start()
            self.assertTrue(_wait_for(lambda: len(runner.calls) >= 3, 3.0))
            sched.stop()
            self.assertTrue(runner.calls)

    def test_rules_reloaded_each_round(self):
        """运行中把开关关掉：跨 interval 不再巡检（热更新，无需重启）。

        BUG-10 修复后 enabled 在**每轮扫描前**重读：关闭后循环只等待+轮询，
        不再进入 _run_scan；本用例锁定"关闭后扫描数不增"。
        """
        runner = StubRunner()
        state = {"enabled": True}

        def loader():
            return ({"enabled": state["enabled"], "scan_interval_s": 0}, [])

        with mock.patch.object(sched_mod, "_MIN_INTERVAL_S", 0):
            sched = PlatformScheduler(runner=runner, rules_loader=loader)
            sched.start()
            self.assertTrue(_wait_for(lambda: len(runner.calls) >= 1))
            state["enabled"] = False
            import time
            time.sleep(0.05)                               # 让关闭生效（可能在途一轮）
            settled = len(runner.calls)
            time.sleep(0.2)                                # 跨多个 interval
            sched.stop()
            self.assertEqual(len(runner.calls), settled)   # 关开关后不再跑

    def test_stop_cancels_in_flight_scan(self):
        gate = threading.Event()
        runner = StubRunner(gate=gate)
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        sched.start()
        self.assertTrue(_wait_for(lambda: runner.calls))   # 首轮扫描已开始并阻塞
        self.assertTrue(sched.stop())
        self.assertTrue(runner.cancel_seen and runner.cancel_seen[0],
                        "停止时在跑的扫描必须看到取消信号")
        gate.set()

    def test_trigger_async_single_flight(self):
        gate = threading.Event()
        runner = StubRunner(gate=gate)
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        sched.start()
        self.assertTrue(_wait_for(lambda: runner.calls))   # 调度扫描占用锁
        self.assertFalse(sched.trigger_async())            # 单飞：不叠加
        gate.set()
        self.assertTrue(_wait_for(lambda: sched.trigger_async()))   # 空闲后可触发
        sched.stop()

    def test_trigger_async_passes_selected_query_ids(self):
        runner = StubRunner()
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        self.assertTrue(sched.trigger_async(query_ids=[7]))
        self.assertTrue(_wait_for(lambda: len(runner.query_id_calls) == 1))
        self.assertEqual(runner.query_id_calls, [[7]])

    def test_scan_exception_never_escapes(self):
        class BoomRunner:
            def scan(self, *, queries=None, cancel_check=None):
                raise RuntimeError("boom")

        sched = PlatformScheduler(runner=BoomRunner(), rules_loader=lambda: RULES_ON)
        summary = sched._run_scan(None)
        self.assertEqual(summary["status"], "failed")
        self.assertIn("boom", summary["error"])
        self.assertEqual(sched.status()["last_scan"]["status"], "failed")

    def test_status_shape(self):
        sched = PlatformScheduler(runner=StubRunner(), rules_loader=lambda: RULES_ON)
        status = sched.status()
        for key in ("enabled", "interval_s", "running", "scan_in_progress",
                    "progress", "last_scan", "last_error", "rule_warnings"):
            self.assertIn(key, status)
        self.assertEqual(status["interval_s"], 900)
        self.assertIsNone(status["progress"])

    def test_status_report_passthrough(self):
        """summary 带 report：status().last_scan.report 透传，且只带
        title/llm_status 两个标量（payload 不背进状态响应）。"""
        summary = dict(OK_SUMMARY,
                       report={"title": "第 1 轮巡检报告", "llm_status": "ok",
                               "payload": {"summary": "不该进状态响应",
                                           "counts": {"queries": 1}}})
        sched = PlatformScheduler(runner=StubRunner(summary=summary),
                                  rules_loader=lambda: RULES_ON)
        sched._run_scan(None)
        last = sched.status()["last_scan"]
        self.assertEqual(last["report"],
                         {"title": "第 1 轮巡检报告", "llm_status": "ok"})

    def test_status_without_report_has_no_key(self):
        """summary 无 report（早退路径/技能不可用）：不加该键——前端据此
        区分"没有报告"与"有报告"，不拿空对象冒充。"""
        sched = PlatformScheduler(runner=StubRunner(),
                                  rules_loader=lambda: RULES_ON)
        sched._run_scan(None)
        self.assertNotIn("report", sched.status()["last_scan"])

    def test_trigger_async_rapid_double_trigger_only_one_started(self):
        """触发单飞（BUG-11）：trigger_async 在**起线程前**原子占位
        （_scan_lock.acquire(blocking=False)），不再有 check-then-start 窗口——
        第一条扫描未收尾期间，第二次触发必须稳定返回 started=False，且全流程
        （含并发线程）只启动一个扫描、绝不并发重叠。全 stub runner，不联网。"""
        import time
        gate = threading.Event()
        log = []
        log_lock = threading.Lock()

        class GatedRunner:
            def scan(self, *, queries=None, cancel_check=None):
                with log_lock:
                    log.append("start")
                gate.wait(5.0)                 # 第一次扫描卡住：放大窗口
                with log_lock:
                    log.append("end")
                return dict(OK_SUMMARY)

        sched = PlatformScheduler(runner=GatedRunner(), rules_loader=lambda: RULES_ON)
        first = sched.trigger_async()
        second = sched.trigger_async()         # 占位已被第一条持有 → 稳定 False
        self.assertTrue(first)
        self.assertFalse(second, "起线程前已原子占位，重复触发必须 started=false")
        gate.set()
        # 等已受理的扫描收尾（只应受理一条）
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with log_lock:
                if log.count("end") == log.count("start"):
                    break
            time.sleep(0.02)
        with log_lock:
            self.assertEqual(log, ["start", "end"], f"只允许一次扫描：{log}")

    def test_trigger_async_concurrent_calls_single_started(self):
        """并发触发（BUG-11）：多线程同时 trigger_async，只有一个 True；
        占位在起线程前完成，其余线程全部看到忙。"""
        import time
        gate = threading.Event()
        started = []
        lock = threading.Lock()

        class GatedRunner:
            def scan(self, *, queries=None, cancel_check=None):
                gate.wait(5.0)
                return dict(OK_SUMMARY)

        sched = PlatformScheduler(runner=GatedRunner(), rules_loader=lambda: RULES_ON)
        barrier = threading.Barrier(8)

        def fire():
            barrier.wait(2.0)
            value = sched.trigger_async()
            with lock:
                started.append(value)

        threads = [threading.Thread(target=fire) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(2.0)
        self.assertEqual(sum(1 for v in started if v), 1,
                         f"并发触发只应有一个 started=true：{started}")
        gate.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and sched._scan_lock.locked():
            time.sleep(0.02)
        self.assertFalse(sched._scan_lock.locked(), "扫描收尾后必须归还单飞占位")

    def test_trigger_async_publishes_progress_and_clears_after_finish(self):
        """手动触发：进行中快照含阶段/百分比/字段/实时 elapsed_s；结束后不残留。"""
        import time
        runner = ProgressRunner()
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        self.assertTrue(sched.trigger_async())
        self.assertTrue(_wait_for(lambda: runner.calls))
        self.assertTrue(_wait_for(
            lambda: (sched.status().get("progress") or {}).get("stage") == "collecting"))
        status = sched.status()
        self.assertTrue(status["scan_in_progress"])
        progress = status["progress"]
        self.assertEqual(progress["stage"], "collecting")
        self.assertEqual(progress["label"], "采集与初筛")
        self.assertEqual(progress["percent"], 12.5)
        self.assertEqual(progress["query"], "话题")
        self.assertEqual(progress["query_index"], 1)
        self.assertEqual(progress["query_total"], 1)
        self.assertIn("正在检索", progress["detail"])
        self.assertIn("elapsed_s", progress)
        self.assertGreaterEqual(progress["elapsed_s"], 0.0)
        first_elapsed = progress["elapsed_s"]
        time.sleep(0.35)
        later = sched.status()["progress"]
        self.assertGreaterEqual(later["elapsed_s"], first_elapsed,
                                "elapsed_s 应随实时轮询增长")
        self.assertGreater(later["elapsed_s"], 0.0)
        self.assertEqual(later["percent"], 12.5)

        runner.collecting_gate.set()
        self.assertTrue(_wait_for(
            lambda: (sched.status().get("progress") or {}).get("stage") == "reporting"))
        reporting = sched.status()["progress"]
        self.assertEqual(reporting["percent"], 90.0)
        self.assertEqual(reporting["label"], "正在生成巡查报告")
        self.assertIn("最长约 10 分钟", reporting["detail"])
        self.assertIn("elapsed_s", reporting)

        runner.reporting_gate.set()
        self.assertTrue(_wait_for(lambda: not sched.status()["scan_in_progress"]))
        done = sched.status()
        self.assertIsNone(done["progress"], "结束后不得向 UI 暴露陈旧进行中进度")
        self.assertEqual(done["last_scan"]["status"], "completed")
        self.assertEqual(runner.emitted[-1]["stage"], "finishing")

    def test_auto_loop_publishes_and_clears_progress(self):
        """自动调度线程同样有初始/阶段进度，结束后 progress 归 None。"""
        runner = ProgressRunner()
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        self.assertTrue(sched.start())
        try:
            self.assertTrue(_wait_for(
                lambda: (sched.status().get("progress") or {}).get("stage") == "collecting"))
            status = sched.status()
            self.assertTrue(status["running"])
            self.assertTrue(status["scan_in_progress"])
            self.assertEqual(status["progress"]["stage"], "collecting")
            runner.collecting_gate.set()
            self.assertTrue(_wait_for(
                lambda: (sched.status().get("progress") or {}).get("stage") == "reporting"))
            self.assertEqual(sched.status()["progress"]["percent"], 90.0)
            runner.reporting_gate.set()
            self.assertTrue(_wait_for(lambda: not sched.status()["scan_in_progress"]))
            self.assertIsNone(sched.status()["progress"])
        finally:
            runner.collecting_gate.set()
            runner.reporting_gate.set()
            self.assertTrue(sched.stop())

    def test_legacy_runner_without_progress_cb_gets_initial_progress(self):
        """旧 StubRunner 不接收 progress_cb：调度器不传它，占位后仍有 preparing 0%。"""
        runner = BlockingLegacyRunner()
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        self.assertTrue(sched.trigger_async())
        try:
            self.assertTrue(runner.started.wait(2.0))
            status = sched.status()
            self.assertTrue(status["scan_in_progress"])
            self.assertEqual(status["progress"]["stage"], "preparing")
            self.assertEqual(status["progress"]["percent"], 0.0)
            self.assertEqual(status["progress"]["label"], "准备巡查")
            self.assertIn("elapsed_s", status["progress"])
        finally:
            runner.release.set()
        self.assertTrue(_wait_for(lambda: not sched.status()["scan_in_progress"]))
        self.assertIsNone(sched.status()["progress"])

    def test_progress_initial_snapshot_is_immediate_before_runner_starts(self):
        """trigger_async 返回后立刻（runner 尚未进入 scan）status 已有 preparing 进度。"""
        gate = threading.Event()
        started = threading.Event()

        class SlowStartRunner:
            def scan(self, *, queries=None, cancel_check=None, progress_cb=None):
                started.set()
                gate.wait(3.0)
                return dict(OK_SUMMARY)

        runner = SlowStartRunner()
        sched = PlatformScheduler(runner=runner, rules_loader=lambda: RULES_ON)
        self.assertTrue(sched.trigger_async())
        try:
            # 立刻读：不等待 runner 真正进入 scan（线程调度可能还没发生）
            immediate = sched.status()
            self.assertTrue(immediate["scan_in_progress"])
            self.assertIsNotNone(immediate["progress"])
            self.assertEqual(immediate["progress"]["stage"], "preparing")
            self.assertEqual(immediate["progress"]["percent"], 0.0)
            self.assertTrue(started.wait(2.0))
        finally:
            gate.set()
        self.assertTrue(_wait_for(lambda: not sched.status()["scan_in_progress"]))
        self.assertIsNone(sched.status()["progress"])


class TestCli(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _run_cli(self, argv, runner=None, scheduler=None):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(argv, runner=runner, scheduler=scheduler)
        return code, buf.getvalue()

    def test_once_ok_exit_zero(self):
        code, out = self._run_cli(["--once"], runner=StubRunner())
        self.assertEqual(code, 0)
        self.assertIn("巡检结果", out)
        self.assertIn("深查 1", out)

    def test_once_failed_exit_one(self):
        code, out = self._run_cli(
            ["--once"], runner=StubRunner(summary=dict(OK_SUMMARY, status="failed",
                                                       error="external_processing_not_authorized")))
        self.assertEqual(code, 1)
        self.assertIn("失败", out)

    def test_once_skipped_prints_authorization_hint(self):
        code, out = self._run_cli(
            ["--once"], runner=StubRunner(summary=dict(OK_SUMMARY, status="skipped",
                                                       error="external_processing_not_authorized")))
        self.assertEqual(code, 0)                          # skipped 是合法状态
        self.assertIn("授权", out)

    def test_once_json_output(self):
        code, out = self._run_cli(["--once", "--json"], runner=StubRunner())
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["counters"]["verified"], 1)

    def test_once_passes_queries(self):
        runner = StubRunner()
        self._run_cli(["--once", "--query", "话题A", "--query", "话题B"], runner=runner)
        self.assertEqual(runner.calls, [["话题A", "话题B"]])

    def test_once_prints_report_section(self):
        """--once 报告段（llm_status=ok）：标题/摘要/话题要点/分析前 3 条
        （带条目 id）/风险/跟进都打印；第 4 条分析不打印（只述前三）。"""
        report = {
            "scan_id": 1, "as_of": "2026-11-24T22:00:00+08:00",
            "scan_status": "completed", "llm_status": "ok",
            "title": "第 1 轮巡检报告", "summary": "本轮覆盖 1 个话题。",
            "counts": {"queries": 1, "candidates": 2, "verified": 1},
            "topic_notes": [{"query": "话题A", "note": "热度上升"}],
            "analysis": [{"point": "要点一", "entry_ids": [3, 4]},
                         {"point": "要点二", "entry_ids": []},
                         {"point": "要点三", "entry_ids": []},
                         {"point": "第四条不该打印", "entry_ids": []}],
            "risks": "存在传播风险", "followups": ["继续观察"],
            "gaps": [], "errors": []}
        code, out = self._run_cli(["--once"],
                                  runner=StubRunner(summary=dict(OK_SUMMARY,
                                                                 report=report)))
        self.assertEqual(code, 0)
        self.assertIn("巡检报告", out)
        self.assertIn("第 1 轮巡检报告", out)
        self.assertIn("本轮覆盖 1 个话题。", out)
        self.assertIn("话题A：热度上升", out)
        self.assertIn("要点一（条目 3, 4）", out)
        self.assertNotIn("第四条不该打印", out)
        self.assertIn("存在传播风险", out)
        self.assertIn("继续观察", out)

    def test_once_prints_six_report_sections_by_topic(self):
        report = {
            "title": "多话题巡检报告", "summary": "本轮完成代码汇总。", "llm_status": "ok",
            "sections": {
                "basic_info": {"scan_id": 9, "as_of": "2026-12-16T10:00:00+08:00",
                               "scan_status": "completed", "topics": ["话题A", "话题B"]},
                "executive_summary": {
                    "summary": "总体结论：两话题有新的候选变化。",
                    "core_conclusions": [{"query": "话题A", "text": "A结论", "entry_ids": [11]}],
                    "key_findings": [{"query": "话题B", "text": "B发现", "entry_ids": [22]}],
                    "main_recommendations": ["继续核对话题B来源"]},
                "scope_methodology": {"sources": ["a.example"],
                    "time_range": {"start": "未提供", "end": "未提供"},
                    "business_scope": ["话题A", "话题B"], "sample_scope": {"candidate_rows": 2},
                    "indicator_definitions": {"E": "代理估计值"},
                    "statistics_scope": "本轮"},
                "core_information": {"topics": [
                    {"query": "话题A", "facts": [{"entry_id": 11, "title": "A来源记录",
                        "source_domain": "a.example", "discovered_at": "未提供",
                        "deep_check_label": "未深查"}], "key_events": [{"entry_id": 11,
                        "title": "A重点条目", "source_domain": "a.example", "risk_level": "urgent",
                        "e_score": 90, "snippet": "A摘要", "deep_check_label": "已深查"}],
                     "opinions": [{"text": "A观点", "entry_ids": [11]}]},
                    {"query": "话题B", "facts": [{"entry_id": 22, "title": "B来源记录",
                        "source_domain": "b.example", "discovered_at": "未提供",
                        "deep_check_label": "已深查"}], "opinions": []}]},
                "insights": {"topics": [{"query": "话题A", "trends": [{"text": "A趋势"}],
                    "comparisons": [], "causes": [], "impacts": [], "problems": [], "opportunities": []},
                    {"query": "话题B", "trends": [], "comparisons": [], "causes": [],
                     "impacts": [], "problems": [{"text": "B问题"}], "opportunities": []}]},
                "risks_limitations": {"risk_distribution": {}, "data_gaps": ["日期未提供"],
                    "sample_bias": "候选样本", "scope_limitations": ["仅本轮"],
                    "uncertainty": "来源覆盖有限", "followups": ["继续观察"]},
            },
        }
        code, out = self._run_cli(["--once"], runner=StubRunner(summary=dict(
            OK_SUMMARY, report=report)))
        self.assertEqual(code, 0)
        for section in ("1. 标题与基本信息", "2. 执行摘要", "3. 数据来源与范围口径",
                        "4. 核心信息总结", "5. 分析洞察", "6. 风险与局限"):
            self.assertIn(section, out)
        self.assertIn("[话题A] 核心结论：A结论", out)
        self.assertIn("[话题B] 关键发现：B发现", out)
        self.assertIn("核心结论（总体）：总体结论：两话题有新的候选变化。", out)
        self.assertIn("主要建议：继续核对话题B来源", out)
        self.assertIn("A重点条目", out)
        self.assertIn("A来源记录", out)
        self.assertIn("B来源记录", out)
        self.assertIn("观点：A观点", out)
        self.assertIn("趋势：A趋势", out)
        self.assertIn("问题：B问题", out)
        self.assertIn("数据缺口：日期未提供", out)

    def test_once_prints_report_degraded_reason(self):
        """llm_status 非 ok：先如实打印未生成叙述性报告的原因，再打印代码
        兜底的标题/摘要；叙事区（analysis 等）不打印。"""
        report = {"title": "第 2 轮巡检报告", "summary": "代码汇总兜底。",
                  "llm_status": "budget_exhausted",
                  "analysis": [{"point": "叙事区不该打印", "entry_ids": [1]}],
                  "topic_notes": [{"query": "q", "note": "n"}]}
        code, out = self._run_cli(["--once"],
                                  runner=StubRunner(summary=dict(OK_SUMMARY,
                                                                 report=report)))
        self.assertEqual(code, 0)
        self.assertIn("本轮未生成叙述性报告（预算耗尽）", out)
        self.assertIn("以下为代码汇总", out)
        self.assertIn("第 2 轮巡检报告", out)
        self.assertIn("代码汇总兜底。", out)
        self.assertNotIn("叙事区不该打印", out)
        self.assertNotIn("q：n", out)

    def test_once_without_report_does_not_crash(self):
        """summary 无 report 键（早退路径/技能不可用）：报告段整段跳过，
        其余输出不变、不炸。"""
        code, out = self._run_cli(["--once"], runner=StubRunner())
        self.assertEqual(code, 0)
        self.assertNotIn("巡检报告", out)
        self.assertIn("巡检结果", out)

    def test_status_command(self):
        stub_sched = mock.Mock()
        stub_sched.status.return_value = {
            "enabled": False, "interval_s": 900, "running": False,
            "scan_in_progress": False, "last_scan": {}, "last_error": "",
            "rule_warnings": []}
        code, out = self._run_cli(["--status"], scheduler=stub_sched)
        self.assertEqual(code, 0)
        self.assertIn("调度器", out)

    def test_serve_disabled_prints_hint(self):
        stub_sched = mock.Mock()
        stub_sched.start.return_value = False
        code, out = self._run_cli(["--serve"], scheduler=stub_sched)
        self.assertEqual(code, 0)
        self.assertIn("enabled=false", out)

    def test_serve_starts_and_stops(self):
        stub_sched = mock.Mock()
        stub_sched.start.return_value = True
        stub_sched.status.return_value = {"running": False}
        code, out = self._run_cli(["--serve"], scheduler=stub_sched)
        self.assertEqual(code, 0)
        stub_sched.start.assert_called_once()
        stub_sched.stop.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
