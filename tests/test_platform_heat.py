# -*- coding: utf-8 -*-
"""平台热度评估测试（P2）：零额外搜索的估计、降级口径、环比（幅度/有符号/五态）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.platform.heat import (estimate_heat, growth_state,  # noqa: E402
                                     relative_change, signed_change)


class TestEstimateHeat(unittest.TestCase):
    def test_results_yield_positive_e(self):
        results = [
            {"url": "https://gov.example.com/1", "title": "通报",
             "snippet": "阅读量 4831.6万"},
            {"url": "https://news.example.com/2", "title": "报道",
             "snippet": "290 条评论"},
        ]
        out = estimate_heat("某话题", results)
        self.assertEqual(out["x"], 2)
        self.assertGreater(out["e"], 0.0)
        self.assertTrue(out["estimated"])               # 代理口径恒为 True
        self.assertIn(out["quality"], ("exact", "estimated"))
        self.assertEqual(out["error"], "")

    def test_empty_results_is_missing(self):
        out = estimate_heat("某话题", [])
        self.assertEqual(out["x"], 0)
        # 公式含 ε=1e-6：x/y/z 全 0 时 E≈7e-05（不是精确 0，也不是"不热"的信号）
        self.assertAlmostEqual(out["e"], 0.0, delta=0.001)
        self.assertEqual(out["quality"], "missing")
        self.assertEqual(out["error"], "")              # 空结果是合法估计，不是错误

    def test_never_raises_on_bad_results(self):
        out = estimate_heat("q", [None, 42, {"url": None}])
        self.assertEqual(out["x"], 0)
        self.assertEqual(out["quality"], "missing")


class TestRelativeChange(unittest.TestCase):
    def test_basic(self):
        # 对称相对变化口径（与 reminders 快照变化幅度一致）：|new−old|/max(|new|,|old|)
        self.assertAlmostEqual(relative_change(150, 100), 1 / 3)
        self.assertAlmostEqual(relative_change(50, 100), 0.5)
        self.assertEqual(relative_change(0, 100), 1.0)
        self.assertEqual(relative_change(100, 100), 0.0)
        self.assertEqual(relative_change(0, 0), 0.0)

    def test_no_previous(self):
        self.assertEqual(relative_change(80, None), 0.0)   # 无旧值 → 无环比

    def test_bad_inputs(self):
        self.assertEqual(relative_change("abc", 10), 0.0)
        self.assertEqual(relative_change(float("nan"), 10), 0.0)
        self.assertEqual(relative_change(float("inf"), 10), 0.0)
        self.assertEqual(relative_change(10, float("nan")), 0.0)

    def test_capped_at_one(self):
        self.assertEqual(relative_change(-500, 100), 1.0)


class TestSignedChange(unittest.TestCase):
    """有符号环比：(new−old)/old；上升为正、下降为负；无基准/坏输入 → None。"""

    def test_up_down_flat(self):
        self.assertAlmostEqual(signed_change(150, 100), 0.5)
        self.assertAlmostEqual(signed_change(50, 100), -0.5)
        self.assertAlmostEqual(signed_change(37.0922, 38.1136),
                               (37.0922 - 38.1136) / 38.1136)
        self.assertEqual(signed_change(100, 100), 0.0)
        self.assertEqual(signed_change(200, 100), 1.0)        # 翻倍 = +100%
        self.assertEqual(signed_change(0, 100), -1.0)         # 跌到 0 = −100%

    def test_no_usable_baseline_is_none(self):
        for old in (None, 0, 0.0, "abc", float("nan"), float("inf"),
                    float("-inf"), True, [1]):
            with self.subTest(old=old):
                self.assertIsNone(signed_change(100, old))

    def test_bad_new_is_none(self):
        for new in (None, "abc", float("nan"), float("inf"), float("-inf"),
                    True, {"e": 1}):
            with self.subTest(new=new):
                self.assertIsNone(signed_change(new, 100))

    def test_decline_is_negative_not_positive_growth(self):
        # 旧口径 relative_change 把下降也算成正幅度；signed_change 必须为负。
        self.assertLess(signed_change(37.0922, 38.1136), 0.0)
        self.assertGreater(signed_change(37.6394, 37.0922), 0.0)


class TestGrowthState(unittest.TestCase):
    """五态：no_baseline / flat / up / down / unknown。"""

    def test_states(self):
        self.assertEqual(growth_state(120, 100), "up")
        self.assertEqual(growth_state(80, 100), "down")
        self.assertEqual(growth_state(100, 100), "flat")
        self.assertEqual(growth_state(0, 100), "down")
        self.assertEqual(growth_state(100, None), "no_baseline")
        self.assertEqual(growth_state(100, 0), "no_baseline")
        self.assertEqual(growth_state(100, 0.0), "no_baseline")
        self.assertEqual(growth_state(None, 100), "unknown")
        self.assertEqual(growth_state("abc", 100), "unknown")
        self.assertEqual(growth_state(float("nan"), 100), "unknown")
        self.assertEqual(growth_state(float("inf"), 100), "unknown")

    def test_no_baseline_takes_precedence_when_both_missing(self):
        # 没有旧基准时先归 no_baseline（首次收录没有历史，不显示"未知"或假 0%）。
        self.assertEqual(growth_state(None, None), "no_baseline")
        self.assertEqual(growth_state(None, 0), "no_baseline")
        self.assertEqual(growth_state("abc", None), "no_baseline")

    def test_bad_baseline_is_no_baseline(self):
        for old in ("abc", float("nan"), float("inf"), True):
            with self.subTest(old=old):
                self.assertEqual(growth_state(100, old), "no_baseline")

    def test_state_agrees_with_signed_change_sign(self):
        for new, old in ((37.0922, 38.1136), (38.1136, 37.0922), (37.5, 37.5)):
            delta = signed_change(new, old)
            expected = "flat" if delta == 0 else ("up" if delta > 0 else "down")
            self.assertEqual(growth_state(new, old), expected)

    def test_state_is_closed_set(self):
        allowed = {"no_baseline", "flat", "up", "down", "unknown"}
        for new, old in ((1, 1), (1, 2), (2, 1), (1, None), (None, 1)):
            self.assertIn(growth_state(new, old), allowed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
