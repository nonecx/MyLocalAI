# -*- coding: utf-8 -*-
"""E7 基线对照：同一批文本直接询问通用大模型（无判定层、无护栏），测自一致性与组别一致率。

关闭进程内缓存以保证重复调用真实上游——温度 0 下的采样漂移正是要测的对象。
输出 docs/paper/data/baseline.json。

用法（仓库根目录）：
  python docs/paper/experiments/bench_baseline.py --repeats 3 --model deepseek-v4.1-flash
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DATA = ROOT / "docs" / "paper" / "data"
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT / "src"))

import bench_api as B  # noqa: E402

CATEGORIES = ("高度疑似水军/煽动性言论", "疑似情绪化谣言", "理性探讨", "情绪化宣泄/普通网络争论")
EXPECTED = {
    "high_risk_agitation": "高度疑似水军/煽动性言论",
    "emotional_rumor": "疑似情绪化谣言",
    "rational_discussion": "理性探讨",
    "emotional_vent": "情绪化宣泄/普通网络争论",
}
SYSTEM = "你是严谨的网络言论分析助手。"
USER_TMPL = ("请判断下面这条网络文本最符合哪一类。先用不超过 40 字说明判断依据，然后必须在最后一行"
             "单独输出：结论：<完整类别名>。类别只能是以下之一：高度疑似水军/煽动性言论；"
             "疑似情绪化谣言；理性探讨；情绪化宣泄/普通网络争论。\n\n文本：{text}")


def parse_label(raw: str) -> str:
    text = raw or ""
    for marker in ("结论：", "结论:"):  # 优先取提示词要求的末行锚点
        idx = text.rfind(marker)
        if idx >= 0:
            tail = text[idx + len(marker):]
            for cat in sorted(CATEGORIES, key=len, reverse=True):
                if cat in tail:
                    return cat
    for cat in sorted(CATEGORIES, key=len, reverse=True):  # 兜底：全文搜类别名
        if cat in text:
            return cat
    return next((ln.strip() for ln in text.splitlines() if ln.strip()), "")


RUBRIC_KEYS = {
    "高度疑似水军/煽动性言论": "high_risk_agitation",
    "疑似情绪化谣言": "emotional_rumor",
    "理性探讨": "rational_discussion",
    "情绪化宣泄/普通网络争论": "emotional_vent",
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--model", default=os.environ.get("MYLOCALAI_NEW_MODEL", "deepseek-v4.1-flash"))
    parser.add_argument("--rubric", action="store_true",
                        help="在提示词中提供四档判定标准（取自 dataset.json 的 labeling_rubric），构成公平对照臂")
    parser.add_argument("--out", default=str(DATA / "baseline.json"))
    args = parser.parse_args()

    rubric_block = ""
    if args.rubric:
        if args.out == str(DATA / "baseline.json"):
            args.out = str(DATA / "baseline_rubric.json")
        dataset = json.loads((Path(__file__).resolve().parent / "dataset.json").read_text(encoding="utf-8"))
        rubric = dataset["labeling_rubric"]
        rubric_block = "判定标准：\n" + "\n".join(
            f"- {cat}：{rubric[key]}" for cat, key in RUBRIC_KEYS.items()) + "\n\n"

    os.environ.setdefault("LLM_PROVIDER", "new")
    os.environ["MYLOCALAI_NEW_MODEL"] = args.model
    os.environ.setdefault("LLM_TIMEOUT_S", "60")
    os.environ.setdefault("LLM_MAX_RETRIES", "1")
    os.environ["MYLOCALAI_MODELS_PATH"] = str(B.prepare_models_config(args.model))
    os.environ["LLM_CACHE_MAX"] = "0"  # 关缓存：重复调用必须真实上游，否则测不到采样漂移

    from mylocalai.llm import llm_client as L

    L.reset_usage()
    L.reset_cache()

    items = B.load_items(12)
    meta = {"started": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "model": L.get_model(),
            "provider": L.get_provider(), "repeats": args.repeats, "n_items": len(items),
            "cache": "disabled", "temperature": 0.0, "rubric_provided": bool(args.rubric)}
    rows = []
    for idx, item in enumerate(items, 1):
        prompt = rubric_block + USER_TMPL.format(text=item["text"])
        for rep in range(args.repeats):
            before = B.snapshot()
            t0 = time.perf_counter()
            out, err = L.chat_text(SYSTEM, prompt, temperature=0.0, max_tokens=400,
                                   enable_thinking=False, namespace="bench_baseline")
            elapsed = time.perf_counter() - t0
            after = B.snapshot()
            label = parse_label(out)
            rows.append({"id": item["id"], "group": item["group"], "repeat": rep,
                         "raw": (out or "")[:120], "error": err, "label": label,
                         "latency_s": round(elapsed, 3), "usage": B.delta(before, after)})
            print(f"[{idx}/{len(items)}] {item['id']} #{rep + 1} -> {label or err}", flush=True)

    os.environ.pop("LLM_CACHE_MAX", None)

    per_item = []
    for item in items:
        labs = [r["label"] for r in rows if r["id"] == item["id"]]
        per_item.append({
            "id": item["id"], "group": item["group"], "labels": labs,
            "self_consistent": len(set(labs)) == 1 and labs[0] != "",
            "rubric_agree": sum(1 for lab in labs if lab == EXPECTED.get(item["group"])),
        })
    agree = sum(p["rubric_agree"] for p in per_item)
    total = len(items) * args.repeats
    summary = {
        "meta": meta,
        "finished": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "n_calls": len(rows),
        "errors": sum(1 for r in rows if r["error"]),
        "self_consistent_items": f"{sum(1 for p in per_item if p['self_consistent'])}/{len(items)}",
        "rubric_agreement": f"{agree}/{total}",
        "label_distribution": {cat: sum(1 for r in rows if r["label"] == cat) for cat in CATEGORIES},
        "mean_latency_s": round(statistics.fmean([r["latency_s"] for r in rows
                                                  if r["latency_s"] is not None]), 3),
        "total_tokens": sum((r.get("usage") or {}).get("tokens", 0) for r in rows),
        "per_item": per_item,
        "rows": rows,
    }
    out_path = Path(args.out)
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k not in ("rows", "per_item")},
                     ensure_ascii=False, indent=2))
    print(f"wrote {out_path}")


if __name__ == "__main__":
    main()
