# -*- coding: utf-8 -*-
"""成本归集跨线程修复（2026-12-07 真实用户体验发现的回归）的隔离测试。

背景：N10 把用量计量从"进程全局快照差"改成"线程本地累积器"后，**在子线程里发起的
LLM 调用**（RumorAgent 的组件补算/Agent 主线程、classic judge 的三路并行组件）不再
记到发起回合账上：
  - 聊天核查的工具段只计入叙述那一次调用；
  - 材料批次逐条成本恒 0（真实体验：batch 汇总 `cost={0,0}`、`cost_source=items`）。
修复：父线程把 `current_usage_totals()` 交给子线程 `attach_usage_totals()`，子线程的
record_usage 直接累到父线程（=本次回合）的累积器，既不丢账也不在并发回合之间串账。
"""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.llm import llm_client  # noqa: E402


class LlmUsageAttributionTests(unittest.TestCase):
    def setUp(self) -> None:
        llm_client.usage_reset()
        self.addCleanup(llm_client.usage_reset)

    def test_child_thread_usage_rolls_into_caller_ledger(self):
        mark = llm_client.usage_mark()
        totals = llm_client.current_usage_totals()
        errors = []

        def child() -> None:
            try:
                llm_client.attach_usage_totals(totals)
                llm_client.record_usage(2, 100)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=child)
        thread.start()
        thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(llm_client.usage_since(mark), {"requests": 2, "tokens": 100})
        # 父线程自己的调用照常计入同一份账
        llm_client.record_usage(1, 5)
        self.assertEqual(llm_client.usage_since(mark), {"requests": 3, "tokens": 105})

    def test_attach_ignores_bad_handle(self):
        mark = llm_client.usage_mark()
        llm_client.attach_usage_totals(None)
        llm_client.attach_usage_totals("not-a-dict")
        llm_client.record_usage(1, 9)
        self.assertEqual(llm_client.usage_since(mark), {"requests": 1, "tokens": 9})

    def test_concurrent_ledgers_do_not_cross_charge(self):
        results = {}
        barrier = threading.Barrier(2)

        def worker(name: str, requests: int) -> None:
            llm_client.usage_reset()
            mark = llm_client.usage_mark()
            barrier.wait()
            llm_client.record_usage(requests, requests * 10)
            results[name] = llm_client.usage_since(mark)

        threads = [threading.Thread(target=worker, args=("a", 1)),
                   threading.Thread(target=worker, args=("b", 5))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results["a"], {"requests": 1, "tokens": 10})
        self.assertEqual(results["b"], {"requests": 5, "tokens": 50})


class RumorAgentAttributionTests(unittest.TestCase):
    def setUp(self) -> None:
        llm_client.usage_reset()
        self.addCleanup(llm_client.usage_reset)

    def _agent(self):
        from mylocalai.rumor.agent import RumorAgent
        # 不建默认 LLM（离线）：只用 _fill_missing / _run_with_deadline 的线程传播
        return RumorAgent(llm=None, funcs={}, use_default_llm=False, deadline_s=10)

    def test_fill_missing_attributes_component_calls_to_caller(self):
        from mylocalai.rumor.state import COMPONENTS

        class FakeState:
            def __init__(self) -> None:
                self.done = set()

            def peek(self, name):
                return {"ok": True} if name in self.done else None

            def ensure(self, name):
                llm_client.record_usage(1, 10)
                self.done.add(name)

        state = FakeState()
        agent = self._agent()
        mark = llm_client.usage_mark()
        agent._fill_missing(state, llm_client.current_usage_totals())
        delta = llm_client.usage_since(mark)
        self.assertGreaterEqual(len(COMPONENTS), 4)    # claims/emotion/aggression/logic/…
        self.assertEqual(delta, {"requests": len(COMPONENTS),
                                 "tokens": 10 * len(COMPONENTS)})

    def test_agent_worker_thread_attributes_usage_to_caller(self):
        agent = self._agent()
        agent._run_agent = lambda state: (llm_client.record_usage(1, 33), [])[1]
        mark = llm_client.usage_mark()
        trace, mode, error = agent._run_with_deadline(
            object(), None, llm_client.current_usage_totals())
        self.assertEqual(error, "")
        self.assertEqual(mode, "agent")
        self.assertEqual(trace["llm_turns"], 0)
        self.assertEqual(llm_client.usage_since(mark), {"requests": 1, "tokens": 33})


class ClassicJudgeAttributionTests(unittest.TestCase):
    def setUp(self) -> None:
        llm_client.usage_reset()
        self.addCleanup(llm_client.usage_reset)

    def test_parallel_components_usage_rolls_into_caller_ledger(self):
        from mylocalai.classic import judge as judge_mod

        def analyzer(name):
            def _fn(text, *args, **kwargs):
                llm_client.record_usage(1, 20)
                return {"emotion_score": 50.0, "source": name}
            return _fn

        emotion = {"emotion_score": 50.0, "emotion_tendency": "中性"}
        attack = {"aggression_level": "中"}
        logic = {"logic_relevance": "中"}
        with mock.patch.object(judge_mod, "analyze_emotion", analyzer("emotion")), \
                mock.patch.object(judge_mod, "analyze_aggression", analyzer("attack")), \
                mock.patch.object(judge_mod, "analyze_logic", analyzer("logic")), \
                mock.patch.object(judge_mod, "generate_report",
                                  return_value="报告正文"):
            mark = llm_client.usage_mark()
            out = judge_mod.judge("这是一段待判定的文本", deadline_s=10)
        self.assertEqual(out["report"], "报告正文")
        # 三个组件都在 ThreadPoolExecutor 子线程里跑；未传播时这里会是 0
        self.assertEqual(llm_client.usage_since(mark)["requests"] >= 3, True)


class ToolNodeThreadAttributionTests(unittest.TestCase):
    """LangGraph ToolNode 在自己的线程池里执行 rumor 工具：工具入口必须 attach 分析账。

    这是 2026-12-07 真实体验复核定位到的第二层漏账点：ToolNode 用
    `ContextThreadPoolExecutor`（只继承 contextvars、不继承 threading.local），
    RumorAgent 的 agent 模式下 claims/emotion/evidence 等组件的 LLM 调用都发生在
    这些工具线程里，父线程累积器收不到。
    """

    def setUp(self) -> None:
        llm_client.usage_reset()
        self.addCleanup(llm_client.usage_reset)

    def _state(self):
        from mylocalai.rumor.state import AnalysisState

        def fake_emotion(text):
            llm_client.record_usage(1, 30)
            return {"emotion_tendency": "中性", "emotion_score": 50.0, "keywords": []}

        return AnalysisState("一段测试文本", funcs={"emotion": fake_emotion})

    @staticmethod
    def _tool(state, name):
        from mylocalai.rumor.tools import build_tools
        return next(t for t in build_tools(state) if getattr(t, "name", "") == name)

    def test_tool_thread_usage_rolls_into_caller_ledger(self):
        state = self._state()
        tool = self._tool(state, "analyze_emotion")
        totals = llm_client.current_usage_totals()
        state.usage_totals = totals
        mark = llm_client.usage_mark()
        out = {}

        def run_tool() -> None:
            out["text"] = tool.invoke({})

        thread = threading.Thread(target=run_tool)
        thread.start()
        thread.join()
        self.assertIn("emotion_tendency", str(out.get("text")))
        self.assertEqual(llm_client.usage_since(mark), {"requests": 1, "tokens": 30})

    def test_without_usage_totals_tool_still_works(self):
        """未设置 usage_totals（旧调用方）→ attach(None) no-op：工具照常、不抛，
        子线程里的调用留在该线程自己的账上（不串到父账，行为与改动前一致）。"""
        state = self._state()
        tool = self._tool(state, "analyze_emotion")
        mark = llm_client.usage_mark()
        out = {}

        def run_tool() -> None:
            out["text"] = tool.invoke({})

        thread = threading.Thread(target=run_tool)
        thread.start()
        thread.join()
        self.assertIn("emotion_tendency", str(out.get("text")))
        self.assertEqual(llm_client.usage_since(mark), {"requests": 0, "tokens": 0})


class BatchCostAttributionTests(unittest.TestCase):
    """批次逐条成本必须能收到"子线程里发起的"分析调用（真实体验回归点）。"""

    def setUp(self) -> None:
        llm_client.usage_reset()
        self.addCleanup(llm_client.usage_reset)

    def test_batch_summary_cost_includes_child_thread_work(self):
        from mylocalai.assistant.tools_batch import run_batch

        class FakeStore:
            def __init__(self) -> None:
                self.items_rows = [{"id": 1, "position": 0, "raw_text": "材料一",
                                    "url": "", "status": "pending"}]
                self.batch = {"id": 7, "title": "t", "source": "text",
                              "item_count": 1, "status": "running", "summary": {}}

            def items(self, batch_id):
                return [dict(row) for row in self.items_rows]

            def get_batch(self, batch_id):
                return dict(self.batch)

            def update_item(self, item_id, **fields):
                for row in self.items_rows:
                    if row["id"] == item_id:
                        row.update(fields)

            def set_batch_status(self, batch_id, status, **kwargs):
                self.batch["status"] = status
                self.batch["summary"] = kwargs.get("summary") or {}

            def evidence_for_dossiers(self, ids):
                return {}

        class FakeDossiers:
            recorded = []

            def start_dossier(self, text, profile_id=None):
                return 11

            def record_analysis(self, dossier_id, result, **kwargs):
                FakeDossiers.recorded.append(dict(kwargs))
                return {"version": 1}

        def verify(text, deep=False, on_component_done=None, cancel_check=None):
            # 模拟 RumorAgent：真正的 LLM 调用发生在它创建的子线程里
            totals = llm_client.current_usage_totals()

            def child():
                llm_client.attach_usage_totals(totals)
                llm_client.record_usage(2, 70)

            thread = threading.Thread(target=child)
            thread.start()
            thread.join()
            return {"label": "疑似谣言", "risk_score": 60, "llm_turns": 2}

        store = FakeStore()
        out = run_batch(7, store=store, dossiers=FakeDossiers(),
                        services={"verify": verify})
        summary = out["summary"]
        self.assertEqual(summary["cost"], {"requests": 2, "tokens": 70})
        self.assertEqual(summary["cost_source"], "items")
        self.assertEqual(FakeDossiers.recorded[0]["requests"], 2)
        self.assertEqual(FakeDossiers.recorded[0]["tokens"], 70)


if __name__ == "__main__":
    unittest.main(verbosity=2)
