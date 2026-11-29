# -*- coding: utf-8 -*-
"""E1 规模与回归：统计源码/测试规模并运行全量离线套件，输出 docs/paper/data/tests.json。

行数口径：原始物理行（含空行与注释行，等价 `wc -l`），由 meta.loc_mode 字段声明。
用法（仓库根目录）：
  python docs/paper/experiments/bench_tests.py
"""

from __future__ import annotations

import json
import platform
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "docs" / "paper" / "data"
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT / "src"))


def count_lines(paths):
    total = 0
    for p in paths:
        with open(p, "r", encoding="utf-8", errors="replace") as fh:
            total += sum(1 for _ in fh)
    return total


def main():
    code_files = sorted((ROOT / "src" / "mylocalai").rglob("*.py"))
    json_files = sorted((ROOT / "src" / "mylocalai").rglob("*.json"))
    test_files = sorted((ROOT / "tests").rglob("test_*.py"))

    loader = unittest.TestLoader()
    suite = loader.discover(str(ROOT / "tests"), pattern="test_*.py")
    print(f"collected {suite.countTestCases()} cases from {len(test_files)} modules, running...",
          flush=True)

    runner = unittest.TextTestRunner(verbosity=0)
    t0 = time.perf_counter()
    result = runner.run(suite)
    elapsed = time.perf_counter() - t0

    payload = {
        "meta": {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "loc_mode": "raw_physical_lines",
        },
        "code_files": len(code_files),
        "code_loc": count_lines(code_files),
        "json_files": len(json_files),
        "json_bytes": sum(f.stat().st_size for f in json_files),
        "test_files": len(test_files),
        "test_loc": count_lines(test_files),
        "cases": result.testsRun,
        "elapsed_s": round(elapsed, 1),
        "skipped": len(result.skipped),
        "failed": len(result.failures) + len(result.errors),
        "failure_names": [t.id().splitlines()[0][:160] for t, _ in (result.failures + result.errors)],
    }
    path = OUT / "tests.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in payload.items() if k != "failure_names"},
                     ensure_ascii=False, indent=2))
    print(f"wrote {path}")


if __name__ == "__main__":
    main()
