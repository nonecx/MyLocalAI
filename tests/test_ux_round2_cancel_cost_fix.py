# -*- coding: utf-8 -*-
"""UX R3-03/N8：取消回合的工具段成本要进会话 turn_costs（原来只记 route）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.llm import llm_client  # noqa: E402
from tests.test_assistant_loop import (  # noqa: E402
    VERIFY_TEXT, LoopTestBase, stub_narrate, stub_route)


class CancelledTurnToolCostTests(LoopTestBase):
    def test_cancelled_turn_records_tool_segment_cost(self):
        flag = {"cancel": False}
        llm_client.usage_reset()
        self.addCleanup(llm_client.usage_reset)

        def verify(text, deep=False, on_component_done=None, cancel_check=None):
            # 模拟工具执行期间真实发生的上游调用，并在执行中触发取消
            llm_client.record_usage(2, 120)
            flag["cancel"] = True
            return {"label": "疑似谣言", "risk_score": 60, "llm_turns": 2}

        out, events = self.run_turn(
            {"route_llm": stub_route("verify_claim", text=VERIFY_TEXT),
             "verify": verify, "narrate_llm": stub_narrate()},
            VERIFY_TEXT, cancel_check=lambda: flag["cancel"])
        self.assertEqual(out.get("degraded"), True)
        self.assertTrue(any(e["event"] == "error" and e.get("code") == "cancelled"
                            for e in events))
        cost = self.sessions.session_cost(self.session_id)
        self.assertTrue(cost["turns"], "取消回合也应落 turn_costs")
        tool = cost["turns"][0]["segments"].get("tool") or {}
        self.assertEqual(tool.get("requests"), 2, "取消回合的工具用量不能丢")
        self.assertEqual(tool.get("tokens"), 120)
        run = self.sessions.runs_for_session(self.session_id)[0]
        self.assertEqual(run["status"], "cancelled")
        self.assertEqual(run["requests"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
