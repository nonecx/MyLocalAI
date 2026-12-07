# -*- coding: utf-8 -*-
"""2026-12-07 第三轮 UX 的三个数据/展示层小修复（隔离测试）。

- R3-06：批次汇总卡 `as_of` 恒为空串 → 用批次收尾时间（updated_at）。
- R3-10：监测 run `status=ok` 但 0 结果无解释 → summary.results_note + 叙述说明。
- R3-11：证据条目 `domain` 恒为空串 → 由 URL 归一化填充。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.assistant import tools_monitor  # noqa: E402
from mylocalai.rumor import evidence  # noqa: E402


class EvidenceDomainTests(unittest.TestCase):
    def test_domain_filled_from_url(self):
        entry = evidence._entry_from_result(
            {"url": "https://www.gov.cn/yaowen/1.html", "title": "t"}, "q")
        self.assertEqual(entry["domain"], "gov.cn")

    def test_bad_or_missing_url_is_empty_not_guess(self):
        for url in ("", None, "not a url", "javascript:alert(1)"):
            entry = evidence._entry_from_result({"url": url, "title": "t"}, "q")
            self.assertEqual(entry["domain"], "")


class MonitorZeroResultExplanationTests(unittest.TestCase):
    def test_note_only_when_zero_results(self):
        self.assertEqual(tools_monitor._results_note(3), "")
        note = tools_monitor._results_note(0)
        self.assertIn("0 结果", note)
        self.assertIn("检索源", note)

    def test_narrative_surfaces_note(self):
        card = {"topic": "隔夜茶", "results_count": 0, "new_count": 0,
                "summary": {"results_note": tools_monitor._results_note(0)}}
        text = tools_monitor._narrative(card)
        self.assertIn("0 结果", text)
        self.assertIn("关键词", text)

    def test_narrative_without_note_stays_clean(self):
        card = {"topic": "隔夜茶", "results_count": 2, "new_count": 1}
        text = tools_monitor._narrative(card)
        self.assertNotIn("0 结果", text)


class _FakeBatchStore:
    """run_batch 需要的最小 store 替身（批次收尾时间可观测）。"""

    def __init__(self) -> None:
        self.items_rows = [{"id": 1, "position": 0, "raw_text": "材料一",
                            "url": "", "status": "pending"}]
        self.batch = {"id": 3, "title": "批次", "source": "text", "item_count": 1,
                      "status": "running", "summary": {}, "updated_at": ""}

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
        self.batch["updated_at"] = "2026-12-07T21:30:00+08:00"

    def evidence_for_dossiers(self, ids):
        return {}


class _FakeDossiers:
    def start_dossier(self, text, profile_id=None):
        return 9

    def record_analysis(self, dossier_id, result, **kwargs):
        return {"version": 1}


class BatchCardAsOfTests(unittest.TestCase):
    def test_summary_card_as_of_uses_batch_updated_at(self):
        from mylocalai.assistant.tools_batch import run_batch

        def verify(text, deep=False, on_component_done=None, cancel_check=None):
            return {"label": "疑似谣言", "risk_score": 60, "llm_turns": 1}

        captured = {}
        import mylocalai.dossier.batch_summary as batch_summary
        real_summary_card = batch_summary.summary_card

        def spy(batch, items, summary=None, as_of=""):
            captured["as_of"] = as_of
            return real_summary_card(batch, items, summary=summary, as_of=as_of)

        with mock.patch.object(batch_summary, "summary_card", side_effect=spy):
            out = run_batch(3, store=_FakeBatchStore(), dossiers=_FakeDossiers(),
                            services={"verify": verify})
        self.assertEqual(captured.get("as_of"), "2026-12-07T21:30:00+08:00")
        self.assertEqual(out["summary"]["cost"], {"requests": 0, "tokens": 0})


if __name__ == "__main__":
    unittest.main(verbosity=2)
