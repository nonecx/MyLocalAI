# -*- coding: utf-8 -*-
"""对比脚本 scripts/compare_research_planner.py 的冒烟测试（恰好 3 例，全离线）。

只锁脚本自身的三条性质，**不把"规划器优于基线"写进断言**——那是模拟世界里的
结论（语料、相关度模型、噪声系数都是人写的），不该由测试套件背书：
  1. 可复现：同一网格跑两遍，逐项指标完全一致；
  2. 不越预算：任何一格、任何一臂，检索/读页/模型调用都不超过 rules.json 的上限；
  3. 入口可用：main() 跑得通，--json 落盘的内容与打印的行数一致，语料自检通过。

脚本在 scripts/ 下（不是包），按路径加载。search_fn / fetch_fn / llm_fn 全是脚本里的
模拟，零网络零 LLM。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.assistant.skills.research.pipeline import load_rules  # noqa: E402


def _load_script():
    path = ROOT / "scripts" / "compare_research_planner.py"
    spec = importlib.util.spec_from_file_location("compare_research_planner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestCompareScript(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cmp = _load_script()

    def test_two_runs_of_the_same_grid_are_identical(self):
        """同一网格跑两遍结果完全一致：模拟引擎与模型桩都是确定性的。"""
        first = self.cmp.grid((1.0, 1.3), scenarios=self.cmp.SCENARIOS[:1])
        second = self.cmp.grid((1.0, 1.3), scenarios=self.cmp.SCENARIOS[:1])
        self.assertEqual(json.dumps(first, ensure_ascii=False, sort_keys=True),
                         json.dumps(second, ensure_ascii=False, sort_keys=True))
        # 1 个主题 × 是否遵守 site: × 2 个噪声系数 × 2 臂
        self.assertEqual(len(first), 1 * 2 * 2 * 2)

    def test_both_arms_respect_the_shared_budgets(self):
        """两臂都不超过 rules.json 的检索/读页/模型调用上限。"""
        rules = load_rules()
        self.assertFalse(rules["planner_enabled"], "对比脚本不得改动默认开关")
        rows = self.cmp.grid((1.0,), scenarios=self.cmp.SCENARIOS[:2])
        self.assertEqual(len(rows), 2 * 2 * 1 * 2)
        for row in rows:
            self.assertLessEqual(row["searches"], rules["max_searches"], row)
            self.assertLessEqual(row["pages"], rules["max_pages"], row)
            self.assertLessEqual(row["llm_calls"], rules["max_llm_calls"], row)
            self.assertEqual(row["arm"] in ("基线", "规划器"), True)

    def test_main_runs_and_writes_matching_json(self):
        """main() 跑得通：语料自检通过，--json 的行数与默认网格一致。"""
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "out.json"
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = self.cmp.main(["--json", str(target)])
            self.assertEqual(code, 0)
            payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(len(payload["rows"]), 3 * 2 * len(self.cmp.NOISE_BOOSTS) * 2)
        self.assertIn("机制验证", buffer.getvalue())
        self.assertNotIn(str(ROOT), json.dumps(payload, ensure_ascii=False),
                         "JSON 的 meta 里不该出现本机路径")


if __name__ == "__main__":
    unittest.main(verbosity=2)
