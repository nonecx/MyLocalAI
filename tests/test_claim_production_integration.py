# -*- coding: utf-8 -*-
"""阶段 0：claim-checking 生产适配器与多主张契约集成测试。

这些用例只验证生产入口的结构接线，不把合成的 ``compile_answer`` fixture 当作
事实核查质量指标：

* ``_wrap_verify_fn`` 是否把同一个 AnalysisState 透传给真实服务；
* 多主张的 claim_id、证据和 assessment 是否一一对应；
* tools_verify 是否保留执行器产出的 validated answer，而不是覆盖成 legacy；
* legacy、授权闸、锚点/ID 拒绝和 raw/normalized offset 边界是否诚实。

全文件不读 .env、不联网、不调用真实模型；真实生产链的语义正确性仍需独立人工
标注集评测，不能由这些契约测试推出。
"""
from __future__ import annotations

import json
import sys
import unittest
from types import SimpleNamespace
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# src-layout package: put this worktree's source ahead of any editable install
# that may point at the caller's dirty checkout.
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(1, str(ROOT))

from mylocalai.assistant import tools_verify  # noqa: E402
from mylocalai.assistant import loop as loop_module  # noqa: E402
from mylocalai.assistant.skills.pipeline import normalize_text  # noqa: E402
from mylocalai.assistant.skills.pipeline import EvidenceSkills  # noqa: E402
from mylocalai.assistant.workflow.claim import execute_claim_checking  # noqa: E402
from mylocalai.assistant.workflow.claim_adapter import run_adapter  # noqa: E402
from mylocalai.assistant.workflow.claim_adapter import (  # noqa: E402
    ClaimAdapterError,
    build_payload,
)
from mylocalai.core.claim_checking import (  # noqa: E402
    validate_claim,
    validate_evidence,
)
from mylocalai.core.claim_workflow import compile_answer  # noqa: E402
from mylocalai.rumor.state import AnalysisState  # noqa: E402
from mylocalai.rumor import claims as claims_module  # noqa: E402


ORIGINAL_TEXT = "报道甲已经发生；报道乙已经结束。"
CLAIM_1 = "报道甲已经发生"
CLAIM_2 = "报道乙已经结束"
PAGE_TEXT_1 = "来源一：报道甲已经发生。"
PAGE_TEXT_2 = "来源二：报道乙已经结束的说法不实。"


class _AuthorizedPolicy:
    """离线授权替身：只让执行器进入传播步骤，不发生任何外发。"""

    def external_allowed(self, provider: str) -> bool:
        return provider in {"public-search", "public-web"}


def _markers() -> dict:
    return {"risk_hits": {}, "credibility_hits": {}, "marker_points": 0,
            "credibility_points": 0, "assertion_signal": True}


def _two_claim_state() -> AnalysisState:
    claims = {
        "has_factual_claim": True,
        "claims": [
            {"claim": CLAIM_1, "has_source": False, "verifiability": "可核实"},
            {"claim": CLAIM_2, "has_source": False, "verifiability": "可核实"},
        ],
        "unsourced_unverifiable": 0,
    }
    return AnalysisState(
        ORIGINAL_TEXT,
        {"claims": lambda text: claims, "markers": lambda text: _markers()},
    )


def _assessment(*, supporting: list[str], contrary: list[str], refuted: bool) -> dict:
    basis = list(contrary) if refuted else []
    return {
        "statement": "按已读材料形成的结构化判断。",
        "supporting_evidence_ids": list(supporting),
        "contrary_evidence_ids": list(contrary),
        "unresolved_evidence_ids": [],
        "refutation_sufficient": bool(refuted),
        "refutation_basis_evidence_ids": basis,
        "concrete_issue_signal": False,
        "issue_basis_evidence_ids": [],
        "proportionate_review_complete": True,
        "review_scope": "仅使用本次 fixture 中已读正文。",
        "limitations": [],
    }


def _verify_payload() -> dict:
    """构造生产新契约形状；正文只作为 compile 时的瞬态校验输入。"""
    start_1 = ORIGINAL_TEXT.index(CLAIM_1)
    start_2 = ORIGINAL_TEXT.index(CLAIM_2)
    quote_1 = CLAIM_1
    quote_2 = "报道乙已经结束的说法不实"
    return {
        "label": "存疑待核实",
        "risk_score": 0,
        "claims": [
            {"claim_id": "C1", "text": CLAIM_1, "original_quote": CLAIM_1,
             "source_span": {"start": start_1, "end": start_1 + len(CLAIM_1)}},
            {"claim_id": "C2", "text": CLAIM_2, "original_quote": CLAIM_2,
             "source_span": {"start": start_2, "end": start_2 + len(CLAIM_2)}},
        ],
        "evidence": [
            {"evidence_id": "E1", "claim_ids": ["C1"], "relation": "supports",
             "source_id": "source-1", "url": "https://example.org/source-1",
             "fetched_at": "2026-12-14T10:00:00+08:00", "quote": quote_1,
             "quote_span": {"start": PAGE_TEXT_1.index(quote_1),
                            "end": PAGE_TEXT_1.index(quote_1) + len(quote_1)},
             "page_text": PAGE_TEXT_1, "title": "来源一", "domain": "example.org",
             "source_kind": "媒体", "independence_group": "source-1"},
            {"evidence_id": "E2", "claim_ids": ["C2"], "relation": "refutes",
             "source_id": "source-2", "url": "https://example.org/source-2",
             "fetched_at": "2026-12-14T10:01:00+08:00", "quote": quote_2,
             "quote_span": {"start": PAGE_TEXT_2.index(quote_2),
                            "end": PAGE_TEXT_2.index(quote_2) + len(quote_2)},
             "page_text": PAGE_TEXT_2, "title": "来源二", "domain": "example.org",
             "source_kind": "媒体", "independence_group": "source-2"},
        ],
        "truth_assessments": {
            "C1": _assessment(supporting=["E1"], contrary=[], refuted=False),
            "C2": _assessment(supporting=[], contrary=["E2"], refuted=True),
        },
        "assessor_ids": {"C1": "fixture/model-a", "C2": "fixture/model-a"},
        "propagation_status": {"C1": "completed", "C2": "completed"},
        "fact_search_status": {"C1": "completed", "C2": "completed"},
        "degraded_components": [],
        "agent_error": "",
        "llm_turns": 0,
        "evidence_book": {"entries": []},
    }


def _compiled_result() -> tuple[dict, dict]:
    payload = _verify_payload()
    answer = compile_answer(
        original_text=ORIGINAL_TEXT,
        claims=payload["claims"],
        evidence=payload["evidence"],
        propagation_records=[],
        truth_assessments=payload["truth_assessments"],
        propagation_status=payload["propagation_status"],
        fact_search_status=payload["fact_search_status"],
        checked_at="2026-12-14T10:02:00+08:00",
        execution_status="completed",
        assessor_ids=payload["assessor_ids"],
    )
    payload["claim_answer"] = answer
    return payload, answer


def _ctx(*, dossiers=None, services=None) -> SimpleNamespace:
    if dossiers is None:
        dossiers = SimpleNamespace(start_dossier=lambda *a, **k: None)
    return SimpleNamespace(
        services=services or {"verify": lambda *a, **k: {}},
        events=SimpleNamespace(emit=lambda *a, **k: None),
        cancel_check=None,
        dossiers=dossiers,
        profile_id=None,
        plan_id="fixture:production-integration",
    )


def _answer_view(answer: dict) -> dict:
    """与 tools_verify 当前向叙述层暴露的 claim_answer 投影保持同一口径。"""
    return {
        "answer_status": answer["answer_status"],
        "checked_at": answer["checked_at"],
        "claims": [{
            "claim_id": item["claim_id"],
            "claim_excerpt": item["claim_excerpt"],
            "truth_assessment": item.get("truth_assessment"),
            "rumor_assessment": item.get("rumor_assessment"),
            "propagation_records": item.get("propagation_records", []),
            "key_evidence": item.get("key_evidence", []),
            "limitations": ((item.get("rumor_assessment") or {}).get("limitations", [])
                            if isinstance(item.get("rumor_assessment"), dict)
                            else item.get("limitations", [])),
        } for item in answer.get("claims", [])],
        "limitations": answer.get("limitations", []),
    }


def _digest_answer(digest: str) -> dict:
    marker = "\n[claim_answer]\n"
    assert marker in digest, "digest 缺少 claim_answer JSON 段"
    raw = digest.split(marker, 1)[1]
    if "\n- 本次结果未保存" in raw:
        raw = raw.split("\n- 本次结果未保存", 1)[0]
    return json.loads(raw)


class VerifyAdapterIntegrationTests(unittest.TestCase):
    def test_wrap_verify_fn_forwards_same_state_and_compute_once(self):
        calls: list[dict] = []
        count = {"claims": 0}

        def claims_fn(text: str) -> dict:
            count["claims"] += 1
            return {"has_factual_claim": True, "claims": [{"claim": CLAIM_1}]}

        state = AnalysisState(ORIGINAL_TEXT, {"claims": claims_fn})
        state.ensure("claims")
        cancel = lambda: False

        def service(text: str, deep: bool = False, *, state=None, cancel_check=None):
            calls.append({"text": text, "deep": deep, "state": state,
                          "cancel_check": cancel_check})
            # 生产 RumorAgent.analyze 的 state 复用契约：不能再建另一份状态。
            state.ensure("claims")
            return {"label": "fixture"}

        wrapped = tools_verify._wrap_verify_fn({"verify": service})
        result = wrapped(ORIGINAL_TEXT, deep=True, state=state, cancel_check=cancel)

        self.assertEqual(result, {"label": "fixture"})
        self.assertEqual(count["claims"], 1)
        self.assertEqual(len(calls), 1)
        self.assertIs(calls[0]["state"], state)
        self.assertIs(calls[0]["cancel_check"], cancel)
        self.assertTrue(calls[0]["deep"])

    def test_real_verify_service_preserves_source_profile_on_shared_state(self):
        profile = {"gov.example": {"refutes": 2}}
        seen: dict = {}

        class FakeRumorAgent:
            def __init__(self, **kwargs):
                seen["source_profile"] = kwargs.get("source_profile")

            def analyze(self, text, *, cancel_check=None, state=None):
                seen["state"] = state
                return {"label": "存疑待核实"}

        state = AnalysisState(ORIGINAL_TEXT, {"claims": lambda text: {
            "has_factual_claim": True, "claims": [{"claim": CLAIM_1}]}})
        owner = SimpleNamespace(dossiers=SimpleNamespace(store=object()))
        with mock.patch.object(loop_module, "_qualified_profile", return_value=profile), \
             mock.patch("mylocalai.rumor.agent.RumorAgent", FakeRumorAgent):
            service = loop_module._real_service("verify", {}, owner=owner)
            service(ORIGINAL_TEXT, state=state)
        self.assertIs(seen["state"], state)
        self.assertEqual(state.source_profile, profile)
        self.assertEqual(seen["source_profile"], profile)

    def test_execute_production_shape_keeps_two_claims_and_evidence_mapping(self):
        state = _two_claim_state()
        payload, _ = _compiled_result()
        propagation_claims: list[list[dict]] = []

        def propagate(claims, *, deadline_s, cancel_check=None):
            propagation_claims.append(list(claims))
            return {"status": "completed", "records": []}

        with mock.patch("mylocalai.assistant.workflow.claim._external_policy",
                        return_value=_AuthorizedPolicy()):
            out = execute_claim_checking(
                ORIGINAL_TEXT,
                deep=False,
                state=state,
                verify_fn=lambda text, **kwargs: payload,
                propagate_fn=propagate,
                budget={"plan_id": "fixture:two-claims"},
            )

        self.assertEqual(out["claim_answer"]["answer_status"], "validated")
        self.assertEqual(out["plan"]["claim_ids"], ["C1", "C2"])
        self.assertEqual([row["claim_id"] for row in out["claim_answer"]["claims"]],
                         ["C1", "C2"])
        self.assertEqual([row["evidence_count"] for row in out["claim_answer"]["claims"]],
                         [1, 1])
        self.assertEqual(propagation_claims, [[
            {"claim_id": "C1", "text": CLAIM_1},
            {"claim_id": "C2", "text": CLAIM_2},
        ]])
        self.assertNotIn("page_text", json.dumps(out["claim_answer"], ensure_ascii=False))
        self.assertNotIn("page_text", json.dumps(out["propagation"], ensure_ascii=False))

    def test_verify_claim_preserves_validated_answer_and_digest_projection(self):
        payload, answer = _compiled_result()
        ctx = _ctx()
        with mock.patch.object(tools_verify, "_execute_claim_plan", return_value=payload), \
             mock.patch.object(tools_verify, "_record", return_value={}):
            out = tools_verify._verify_claim(ctx, ORIGINAL_TEXT)

        self.assertIs(out["claim_answer"], answer)
        self.assertEqual(out["claim_answer"]["answer_status"], "validated")
        self.assertEqual([row["claim_id"] for row in out["claim_answer"]["claims"]],
                         ["C1", "C2"])
        self.assertEqual(_digest_answer(out["digest"]), _answer_view(answer))
        self.assertNotIn("page_text", json.dumps(out, ensure_ascii=False))

    def test_legacy_result_still_returns_insufficient_transitional_answer(self):
        legacy = {
            "label": "高风险谣言", "risk_score": 90,
            "claims": [{"claim": CLAIM_1}, {"claim": CLAIM_2}],
            "evidence_book": {"entries": []}, "llm_turns": 1,
            "degraded_components": [], "agent_error": "",
        }
        with mock.patch.object(tools_verify, "_execute_claim_plan", return_value=legacy), \
             mock.patch.object(tools_verify, "_record", return_value={}):
            out = tools_verify._verify_claim(_ctx(), ORIGINAL_TEXT)

        self.assertEqual(out["claim_answer"]["answer_status"], "insufficient_data")
        self.assertTrue(all(row["rumor_state"] is None
                            for row in out["claim_answer"]["claims"]))
        self.assertNotIn("risk_score", json.dumps(out["claim_answer"], ensure_ascii=False))

    def test_recheck_preserves_executor_answer(self):
        payload, answer = _compiled_result()
        row = {"id": 7, "input_text": ORIGINAL_TEXT, "claim_excerpt": CLAIM_1,
               "profile_id": None}
        dossiers = SimpleNamespace(
            store=SimpleNamespace(get_dossier=lambda dossier_id: row),
            compare_versions=lambda dossier_id: {},
        )
        with mock.patch.object(tools_verify, "_execute_claim_plan", return_value=payload), \
             mock.patch.object(tools_verify, "_record", return_value={}):
            out = tools_verify._recheck_dossier(_ctx(dossiers=dossiers), 7)

        self.assertIs(out["claim_answer"], answer)
        self.assertEqual(out["claim_answer"]["answer_status"], "validated")
        self.assertEqual([row["claim_id"] for row in out["claim_answer"]["claims"]],
                         ["C1", "C2"])
        self.assertNotIn("page_text", json.dumps(out, ensure_ascii=False))

    def test_claim_adapter_maps_normalized_spans_to_raw_and_keeps_only_transient_pages(self):
        raw = "  😀报道甲　 事件\n\n已经发生；\n报道乙已经结束。  "
        normalized = normalize_text(raw)
        page1 = "来源一：报道甲 事件 已经发生。"
        page2 = "来源二：报道乙已经结束。"
        quote1, quote2 = "报道甲 事件 已经发生", "报道乙已经结束"
        skills_result = {
            "data": {
                "claims": [
                    {"claim_id": "C1", "text": quote1,
                     "source_span": {"start": normalized.index(quote1),
                                     "end": normalized.index(quote1) + len(quote1)}},
                    {"claim_id": "C2", "text": quote2,
                     "source_span": {"start": normalized.index(quote2),
                                     "end": normalized.index(quote2) + len(quote2)}},
                ],
                "evidence": [
                    {"evidence_id": "E1", "claim_ids": ["C1"], "relation": "supports",
                     "source_id": "source-1", "url": "https://example.org/1",
                     "fetched_at": "2026-12-14T10:00:00+08:00", "quote": quote1,
                     "quote_span": {"start": page1.index(quote1),
                                    "end": page1.index(quote1) + len(quote1)}},
                    {"evidence_id": "E2", "claim_ids": ["C2"], "relation": "unclear",
                     "source_id": "source-2", "url": "https://example.org/2",
                     "fetched_at": "2026-12-14T10:01:00+08:00", "quote": quote2,
                     "quote_span": {"start": page2.index(quote2),
                                    "end": page2.index(quote2) + len(quote2)}},
                ],
            },
        }
        payload = build_payload(raw, skills_result, {"E1": page1, "E2": page2})
        for claim in payload["claims"]:
            span = claim["source_span"]
            self.assertEqual(raw[span["start"]:span["end"]], claim["original_quote"])
        self.assertEqual(payload["claims"][0]["original_quote"], raw[
            payload["claims"][0]["source_span"]["start"]:
            payload["claims"][0]["source_span"]["end"]])
        self.assertEqual([item["page_text"] for item in payload["evidence"]], [page1, page2])

    def test_claim_adapter_rejects_forged_normalized_span(self):
        raw = "😀甲  事件已经发生"
        normalized = normalize_text(raw)
        payload = {"data": {"claims": [{"claim_id": "C1", "text": "伪造主张",
                                            "source_span": {"start": 3, "end": 6}}],
                             "evidence": []}}
        self.assertNotEqual(normalized[3:6], "伪造主张")
        with self.assertRaises(ClaimAdapterError):
            build_payload(raw, payload, {})

    def test_claim_adapter_rejects_unknown_claim_link_and_duplicate_evidence_id(self):
        raw = "甲事件确实发生。"
        quote = raw
        page = "来源正文：甲事件确实发生。"
        span = {"start": 0, "end": len(raw)}
        ev = {"evidence_id": "E1", "claim_ids": ["missing"], "relation": "supports",
              "source_id": "source-1", "url": "https://example.org/a",
              "fetched_at": "2026-12-14T10:00:00+08:00", "quote": "甲事件确实发生",
              "quote_span": {"start": page.index("甲事件确实发生"),
                             "end": page.index("甲事件确实发生") + len("甲事件确实发生")}}
        result = {"data": {"claims": [{"claim_id": "C1", "text": quote,
                                        "source_span": span}], "evidence": [ev]}}
        with self.assertRaises(ClaimAdapterError):
            build_payload(raw, result, {"E1": page})
        ev["claim_ids"] = ["C1"]
        result["data"]["evidence"] = [ev, dict(ev)]
        with self.assertRaises(ClaimAdapterError):
            build_payload(raw, result, {"E1": page})

    def test_run_adapter_clears_page_bodies_from_reused_service_instance(self):
        raw = "甲事件确实发生"
        page = "来源页：甲事件确实发生。"
        quote = "甲事件确实发生"
        skills_result = {"status": "completed", "data": {
            "claims": [{"claim_id": "C1", "text": raw,
                        "source_span": {"start": 0, "end": len(raw)},
                        "claim_status": "checkable"}],
            "evidence": [{"evidence_id": "E1", "claim_ids": ["C1"],
                          "relation": "supports", "source_id": "s1",
                          "url": "https://example.org/a",
                          "fetched_at": "2026-12-14T10:00:00+08:00",
                          "quote": quote,
                          "quote_span": {"start": page.index(quote),
                                         "end": page.index(quote) + len(quote)}}]},
        }

        class ReusedSkills:
            _transient_page_texts = {}
            def run(self, text, *, cancel_check=None, deadline=None, include_page_text=False):
                self._transient_page_texts = {"E1": page}
                return skills_result

        instance = ReusedSkills()
        payload = run_adapter(raw, {"evidence_skills": instance}, authorized=True)
        self.assertEqual(payload["evidence"][0]["page_text"], page)
        self.assertEqual(instance._transient_page_texts, {})

    def test_claim_adapter_path_compiles_partial_and_strips_transient_pages(self):
        state = _two_claim_state()
        raw = ORIGINAL_TEXT
        page1, page2 = PAGE_TEXT_1, PAGE_TEXT_2
        quote1, quote2 = CLAIM_1, "报道乙已经结束"
        skills_result = {
            "data": {
                "claims": [
                    {"claim_id": "C1", "text": quote1,
                     "source_span": {"start": raw.index(quote1),
                                     "end": raw.index(quote1) + len(quote1)}},
                    {"claim_id": "C2", "text": "报道乙已经结束",
                     "source_span": {"start": raw.index("报道乙已经结束"),
                                     "end": raw.index("报道乙已经结束") + len("报道乙已经结束")}},
                ],
                "evidence": [
                    {"evidence_id": "E1", "claim_ids": ["C1"], "relation": "supports",
                     "source_id": "source-1", "url": "https://example.org/1",
                     "fetched_at": "2026-12-14T10:00:00+08:00", "quote": quote1,
                     "quote_span": {"start": page1.index(quote1),
                                    "end": page1.index(quote1) + len(quote1)}},
                    {"evidence_id": "E2", "claim_ids": ["C2"], "relation": "refutes",
                     "source_id": "source-2", "url": "https://example.org/2",
                     "fetched_at": "2026-12-14T10:01:00+08:00", "quote": quote2,
                     "quote_span": {"start": page2.index(quote2),
                                    "end": page2.index(quote2) + len(quote2)}},
                ],
            },
        }

        class SkillsStub:
            def run(self, text, *, cancel_check=None, deadline=None, include_page_text=False):
                self.called_with = {"text": text, "include_page_text": include_page_text}
                self._transient_page_texts = {"E1": page1, "E2": page2}
                return skills_result

        skills = SkillsStub()
        services = {"verify": lambda text, deep=False, *, state=None, cancel_check=None: {
            "label": "存疑待核实", "risk_score": 0, "claims": [],
            "evidence_book": {"entries": []}, "llm_turns": 0,
        }, "evidence_skills": lambda: skills}
        wrapped = tools_verify._wrap_verify_fn(services)
        cancel = lambda: False
        with mock.patch.object(tools_verify, "_external_policy", return_value=_AuthorizedPolicy()), \
             mock.patch("mylocalai.assistant.workflow.claim._external_policy",
                        return_value=_AuthorizedPolicy()):
            result = execute_claim_checking(
                raw, deep=False, state=state, verify_fn=wrapped,
                propagate_fn=lambda claims, **kw: {"status": "completed", "records": []},
                cancel_check=cancel)
        self.assertEqual(skills.called_with, {"text": raw, "include_page_text": True})
        self.assertEqual(result["claim_answer"]["answer_status"], "partial")
        self.assertEqual([item["assessment_status"] for item in result["claim_answer"]["claims"]],
                         ["partial", "partial"])
        self.assertTrue(all(item["rumor_assessment"]["state"] == "propagation_insufficient"
                            for item in result["claim_answer"]["claims"]))
        self.assertNotIn("page_text", json.dumps(result, ensure_ascii=False))
        self.assertEqual(result["label"], "存疑待核实")

    def test_claim_adapter_is_not_called_without_public_authorization(self):
        calls = []

        class SkillsStub:
            def run(self, *args, **kwargs):
                calls.append((args, kwargs))
                return {}

        services = {"verify": lambda text, deep=False, **kw: {"label": "legacy"},
                    "evidence_skills": SkillsStub()}
        wrapped = tools_verify._wrap_verify_fn(services)
        with mock.patch.object(tools_verify, "_external_policy", return_value=None):
            result = wrapped(ORIGINAL_TEXT, deep=False)
        self.assertEqual(result["label"], "legacy")
        self.assertNotIn("_claim_adapter", result)
        self.assertEqual(calls, [])

    def test_verify_and_recheck_tool_entries_keep_transient_pages_out_of_storage(self):
        page = "来源一：报道甲已经发生。"
        quote = "报道甲已经发生"
        start = ORIGINAL_TEXT.index(CLAIM_1)
        skills_result = {"status": "completed", "data": {
            "claims": [{"claim_id": "X", "text": CLAIM_1,
                        "source_span": {"start": start, "end": start + len(CLAIM_1)},
                        "claim_status": "checkable"}],
            "evidence": [{"evidence_id": "E1", "claim_ids": ["X"],
                          "relation": "supports", "source_id": "s1",
                          "url": "https://example.org/a",
                          "fetched_at": "2026-12-14T10:00:00+08:00",
                          "quote": quote,
                          "quote_span": {"start": page.index(quote),
                                         "end": page.index(quote) + len(quote)}}]},
        }

        class StateStub:
            def __init__(self, text, funcs=None):
                self.text = text
                self.source_profile = None
            def ensure(self, key):
                if key == "claims":
                    return {"has_factual_claim": True,
                            "claims": [{"claim": CLAIM_1}], "unsourced_unverifiable": 0}
                return _markers()

        class SkillsStub:
            def run(self, text, *, cancel_check=None, deadline=None, include_page_text=False):
                self._transient_page_texts = {"E1": page}
                return skills_result

        recorded = []
        dossiers = SimpleNamespace(
            start_dossier=lambda *a, **k: 7,
            store=SimpleNamespace(get_dossier=lambda dossier_id: {
                "id": 7, "input_text": ORIGINAL_TEXT, "claim_excerpt": CLAIM_1,
                "profile_id": None}),
            compare_versions=lambda dossier_id: {},
        )
        services = {"verify": lambda text, deep=False, *, state=None, cancel_check=None: {
            "label": "存疑待核实", "risk_score": 0, "claims": [{"claim": CLAIM_1}],
            "evidence_book": {"entries": []}, "llm_turns": 0,
        }, "evidence_skills": lambda: SkillsStub()}
        ctx = _ctx(dossiers=dossiers, services=services)

        def invoke(handler, *args):
            with mock.patch("mylocalai.assistant.workflow.claim.AnalysisState", StateStub), \
                 mock.patch.object(tools_verify, "_external_policy",
                                   return_value=_AuthorizedPolicy()), \
                 mock.patch("mylocalai.assistant.workflow.claim._external_policy",
                            return_value=_AuthorizedPolicy()), \
                 mock.patch.object(tools_verify, "_wrap_propagate_fn",
                                   return_value=lambda claims, **kw: {
                                       "status": "completed", "records": []}), \
                 mock.patch.object(tools_verify, "_record",
                                   side_effect=lambda ctx, did, result, **kw:
                                   recorded.append(result) or {}):
                return handler(ctx, *args)

        verify_out = invoke(tools_verify._verify_claim, ORIGINAL_TEXT)
        recheck_out = invoke(tools_verify._recheck_dossier, 7)
        self.assertEqual(verify_out["claim_answer"]["answer_status"], "partial")
        self.assertEqual(recheck_out["claim_answer"]["answer_status"], "partial")
        self.assertEqual(len(recorded), 2)
        for payload in (recorded, verify_out, recheck_out):
            self.assertNotIn("page_text", json.dumps(payload, ensure_ascii=False))


class ClaimContractBoundaryTests(unittest.TestCase):
    def test_evidence_skills_never_returns_transient_page_map(self):
        skills = EvidenceSkills(llm_fn=lambda *args: {})
        result = skills.run("", include_page_text=True)
        self.assertNotIn("_transient_page_texts", result)
        self.assertEqual(skills._transient_page_texts, {})

    def test_claim_extractor_anchors_optional_quote_in_raw_codepoint_offsets(self):
        raw = "😀先说背景。甲事件确实发生了。"
        quote = "甲事件确实发生了。"
        with mock.patch.object(claims_module, "chat_json", return_value=({
                "has_factual_claim": True,
                "claims": [{"claim": "甲事件发生", "has_source": False,
                           "verifiability": "可核实", "original_quote": quote}],
            }, "")):
            result = claims_module.extract_claims(raw)
        claim = result["claims"][0]
        self.assertEqual(claim["original_quote"], quote)
        self.assertEqual(raw[claim["source_span"]["start"]:claim["source_span"]["end"]], quote)
        self.assertEqual(claim["source_span"]["start"], raw.index(quote))

    def test_claim_extractor_omits_unmatched_optional_quote(self):
        raw = "甲事件确实发生了。"
        with mock.patch.object(claims_module, "chat_json", return_value=({
                "has_factual_claim": True,
                "claims": [{"claim": "甲事件发生", "has_source": False,
                           "verifiability": "可核实", "original_quote": "模型改写的引文"}],
            }, "")):
            result = claims_module.extract_claims(raw)
        self.assertNotIn("original_quote", result["claims"][0])
        self.assertNotIn("source_span", result["claims"][0])

    def test_unauthorized_propagation_is_zero_call(self):
        state = _two_claim_state()
        calls: list = []
        legacy = {"label": "存疑待核实", "claims": [{"claim": CLAIM_1}],
                  "evidence_book": {"entries": []}, "llm_turns": 0,
                  "degraded_components": [], "agent_error": ""}
        with mock.patch("mylocalai.assistant.workflow.claim._external_policy",
                        return_value=None):
            out = execute_claim_checking(
                ORIGINAL_TEXT,
                deep=False,
                state=state,
                verify_fn=lambda text, **kwargs: legacy,
                propagate_fn=lambda *args, **kwargs: calls.append(1),
            )

        self.assertEqual(calls, [])
        self.assertEqual(out["propagation"]["status"], "not_applicable")
        self.assertEqual(out["plan"]["steps"]["collect_propagation"]["status"],
                         "not_triggered")

    def test_bad_span_and_unknown_claim_id_are_rejected(self):
        original = "一条可核实主张。"
        with self.assertRaises(ValueError):
            validate_claim({
                "claim_id": "C1", "text": "一条可核实主张", "original_quote": "错误引文",
                "source_span": {"start": 0, "end": len("一条可核实主张")},
            }, original)

        page = "来源正文。"
        quote = "来源正文"
        with self.assertRaises(ValueError):
            validate_evidence({
                "evidence_id": "E1", "claim_ids": ["C9"], "relation": "supports",
                "source_id": "source-1", "url": "https://example.org/source",
                "fetched_at": "2026-12-14T10:00:00+08:00", "quote": quote,
                "quote_span": {"start": 0, "end": len(quote)},
            }, ["C1"], page)

    def test_normalized_offset_cannot_be_used_as_raw_offset(self):
        raw = "😀甲　  事件\n\n已经发生"
        raw_quote = "事件\n\n已经发生"
        raw_start = raw.index(raw_quote)
        accepted = validate_claim({
            "claim_id": "C1", "text": "事件已经发生", "original_quote": raw_quote,
            "source_span": {"start": raw_start, "end": raw_start + len(raw_quote)},
        }, raw)
        self.assertEqual(accepted["offset_unit"], "unicode_codepoint")

        normalized = normalize_text(raw)
        normalized_span = {"start": normalized.index("事件 已经发生"),
                           "end": normalized.index("事件 已经发生") + len("事件 已经发生")}
        with self.assertRaises(ValueError):
            validate_claim({
                "claim_id": "C1", "text": "事件已经发生", "original_quote": raw_quote,
                "source_span": normalized_span,
            }, raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
