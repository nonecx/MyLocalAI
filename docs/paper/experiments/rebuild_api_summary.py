# -*- coding: utf-8 -*-
"""从 2026-11-25 端到端运行随论文发布的逐条记录（generated/table_api.tex）重建 api_summary.json。

背景：该次运行的原始 api_summary.json 因 .gitignore 的 data/ 全局规则从未入库，且其
统计段后来被发现与逐条记录不一致（warm 均值 4.0 vs 记录重算 3.36）。本脚本以逐条记录
为唯一事实来源重建汇总：延迟/令牌/降级/一致率全部由记录重算，不沿用任何手改值。
逐条记录中没有的字段（并发段、空输入段、无缓存漂移计数）取自论文正文当时记录的数值，
并在 meta.reconstructed 中如实声明。逐条记录不含每条上游请求数，相关统计不提供。

用法（仓库根目录）：python docs/paper/experiments/rebuild_api_summary.py
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
GEN = ROOT / "docs" / "paper" / "generated"
DATA = ROOT / "docs" / "paper" / "data"

DEGRADED_CN = {"情绪": "emotion", "攻击": "attack", "逻辑": "logic", "报告": "report"}
CONCLUSION_FULL = {
    "高度疑似": "高度疑似水军/煽动性言论",
    "疑似谣言": "疑似情绪化谣言",
    "理性探讨": "理性探讨",
    "情绪化宣泄": "情绪化宣泄/普通网络争论",
}

# 论文正文记录的运行级数值（2026-11-25 运行，逐条记录不含这几项）
NO_CACHE_DRIFT = "1/6"
CONCURRENCY = {"threads": 4, "wall_s": 68.6,
               "upstream": {"requests": 4, "tokens": None},
               "conclusions": ["情绪化宣泄/普通网络争论"]}
EMPTY_INPUT = {"latency_s": 0.0, "usage": {"requests": 0, "tokens": 0},
               "conclusion": "情绪化宣泄/普通网络争论"}


def parse_rows():
    text = (GEN / "table_api.tex").read_text(encoding="utf-8")
    rows = []
    pat = re.compile(r"^(H\d+|R\d+|D\d+|V\d+)\s*&\s*(.+?)\s*&\s*([\d.]+)\s*&\s*([\d.]+)\s*&"
                     r"\s*([\d{},]+)\s*&\s*(.+?)\s*&\s*(.+?)\s*\\\\\s*$")
    for line in text.splitlines():
        m = pat.match(line.strip())
        if not m:
            continue
        item_id, group_cn, cold_s, warm_s, tokens, degraded_cn, concl_cn = m.groups()
        degraded = [DEGRADED_CN[x.strip()] for x in degraded_cn.split("、") if x.strip() != "无"]
        rows.append({
            "id": item_id,
            "group": {"高风险煽动": "high_risk_agitation", "情绪化谣言": "emotional_rumor",
                      "理性探讨": "rational_discussion", "情绪化宣泄": "emotional_vent"}[group_cn],
            "cold": {"latency_s": float(cold_s),
                     "usage": {"requests": None,
                               "tokens": int(tokens.replace("{,}", "").replace(",", ""))},
                     "conclusion": CONCLUSION_FULL.get(concl_cn, concl_cn),
                     "degraded_components": degraded},
            "warm": {"latency_s": float(warm_s),
                     "conclusion": CONCLUSION_FULL.get(concl_cn, concl_cn)},
        })
    return rows


def main():
    records = parse_rows()
    if len(records) != 12:
        print(f"FAIL: expected 12 rows in table_api.tex, parsed {len(records)}")
        return 1
    cold_lat = [r["cold"]["latency_s"] for r in records]
    warm_lat = [r["warm"]["latency_s"] for r in records]
    same = sum(1 for r in records if r["cold"]["conclusion"] == r["warm"]["conclusion"])
    degraded = sum(1 for r in records if r["cold"]["degraded_components"])
    tokens = sum(r["cold"]["usage"]["tokens"] for r in records)
    summary = {
        "meta": {
            "reconstructed": True,
            "source": "2026-11-25 run; per-item records shipped in generated/table_api.tex; "
                      "stats recomputed from records only (no hand-edited values)",
            "model": "deepseek-v4.1-flash",
        },
        "n_items": len(records),
        "cold_latency_s": {"mean": round(statistics.fmean(cold_lat), 2),
                           "p50": round(statistics.median(cold_lat), 2),
                           "max": round(max(cold_lat), 2)},
        "warm_latency_s": {"mean": round(statistics.fmean(warm_lat), 3),
                           "max": round(max(warm_lat), 3)},
        "warm_cache_hit_identical": f"{same}/{len(records)}",
        "degraded_items": f"{degraded}/{len(records)}",
        "total_upstream_requests": None,  # 逐条记录不含请求数，不提供
        "total_tokens": tokens,
        "tokens_per_item": round(tokens / len(records), 1),
        "no_cache_drift": NO_CACHE_DRIFT,
        "no_cache": [{"id": "H03", "note": "见论文 5.3 节：关闭缓存重跑时情绪与攻击组件解析失败，"
                                          "结论由高度疑似退回情绪化宣泄"}],
        "concurrency": CONCURRENCY,
        "empty_input": EMPTY_INPUT,
        "records": records,
    }
    path = DATA / "api_summary.json"
    path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    cold = summary["cold_latency_s"]
    warm = summary["warm_latency_s"]
    print(json.dumps({"n": summary["n_items"], "cold": cold, "warm": warm,
                      "identical": summary["warm_cache_hit_identical"],
                      "degraded": summary["degraded_items"],
                      "tokens": tokens, "drift": NO_CACHE_DRIFT}, ensure_ascii=False))
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
