# -*- coding: utf-8 -*-
"""Narrow production bridge from EvidenceSkills to the claim compiler.

This adapter is deliberately conservative.  It reuses the existing EvidenceSkills
search/fetch/LLM service and only emits a compiler payload when every claim/evidence
anchor can be validated.  EvidenceSkills relations are observations, not truth
assessments; all evidence therefore remains unresolved and the compiled answer is
partial/awaiting further review rather than a new verdict.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from mylocalai.assistant.skills.pipeline import normalize_text


class ClaimAdapterError(ValueError):
    """Raised when a skills result cannot safely enter the claim compiler."""


def _normalized_map(raw: str) -> Tuple[str, list[int]]:
    """Return normalize_text(raw) and a normalized-codepoint -> raw index map."""
    chars: list[str] = []
    positions: list[int] = []
    pending_space: Optional[int] = None
    for index, char in enumerate(raw):
        if char.isspace():
            if chars:
                pending_space = pending_space if pending_space is not None else index
            continue
        if pending_space is not None:
            chars.append(" ")
            positions.append(pending_space)
            pending_space = None
        chars.append(char)
        positions.append(index)
    return "".join(chars), positions


def _raw_span(raw: str, normalized: str, positions: list[int], span: Any) -> Tuple[str, Dict[str, int]]:
    if not isinstance(span, dict):
        raise ClaimAdapterError("claim source_span is missing")
    start, end = span.get("start"), span.get("end")
    if (isinstance(start, bool) or isinstance(end, bool) or
            not isinstance(start, int) or not isinstance(end, int) or
            start < 0 or end <= start or end > len(normalized) or end > len(positions)):
        raise ClaimAdapterError("claim source_span is invalid")
    raw_start = positions[start]
    raw_end = positions[end - 1] + 1
    quote = raw[raw_start:raw_end]
    if not quote.strip() or quote != raw[raw_start:raw_end]:
        raise ClaimAdapterError("claim source span cannot be mapped to raw text")
    return quote, {"start": raw_start, "end": raw_end}


def _service_instance(services: Any) -> Any:
    try:
        factory = services["evidence_skills"]
    except Exception as exc:  # noqa: BLE001
        raise ClaimAdapterError("evidence_skills service unavailable") from exc
    skills = factory() if callable(factory) else factory
    if skills is None or not hasattr(skills, "run"):
        raise ClaimAdapterError("evidence_skills service has no run method")
    return skills


def _deadline() -> Optional[float]:
    try:
        from mylocalai.llm import llm_cache
        return llm_cache.deadline_at()
    except Exception:  # noqa: BLE001
        return None


def build_payload(raw_text: str, skills_result: Any,
                  transient_pages: Any = None) -> Dict[str, Any]:
    """Validate and convert one result plus its private transient page anchors."""
    if not isinstance(skills_result, dict):
        raise ClaimAdapterError("evidence skills returned a bad shape")
    data = skills_result.get("data")
    if not isinstance(data, dict):
        raise ClaimAdapterError("evidence skills data is missing")
    rows = data.get("claims")
    evidence_rows = data.get("evidence")
    page_texts = transient_pages
    if not isinstance(rows, list) or not rows or not isinstance(evidence_rows, list):
        raise ClaimAdapterError("evidence skills produced no structured claims/evidence")
    if not isinstance(page_texts, dict):
        raise ClaimAdapterError("transient page text bridge is missing")

    normalized, positions = _normalized_map(raw_text)
    if normalized != normalize_text(raw_text):
        raise ClaimAdapterError("raw normalization map mismatch")
    claims = []
    id_map: Dict[str, str] = {}
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ClaimAdapterError("claim row is not an object")
        if row.get("claim_status") not in (None, "checkable"):
            # Do not promote opinions/non-checkable text into the factual answer.
            continue
        old_id = str(row.get("claim_id") or f"C{index}")
        new_id = f"C{index}"
        if old_id in id_map:
            raise ClaimAdapterError("duplicate claim id")
        text = str(row.get("text") or "").strip()
        if not text:
            raise ClaimAdapterError("claim text is empty")
        span = row.get("source_span")
        if not isinstance(span, dict):
            raise ClaimAdapterError("claim source_span is missing")
        start, end = span.get("start"), span.get("end")
        if (isinstance(start, bool) or isinstance(end, bool) or
                not isinstance(start, int) or not isinstance(end, int) or
                start < 0 or end <= start or end > len(normalized)):
            raise ClaimAdapterError("claim source_span is invalid")
        if normalized[start:end] != normalize_text(text):
            raise ClaimAdapterError("claim text does not match normalized source span")
        quote, source_span = _raw_span(raw_text, normalized, positions, span)
        id_map[old_id] = new_id
        claims.append({"claim_id": new_id, "text": text,
                       "original_quote": quote, "source_span": source_span})

    evidence = []
    evidence_ids = []
    seen_evidence_ids = set()
    for row in evidence_rows:
        if not isinstance(row, dict):
            raise ClaimAdapterError("evidence row is not an object")
        evidence_id = str(row.get("evidence_id") or "").strip()
        if not evidence_id or evidence_id in seen_evidence_ids:
            raise ClaimAdapterError("evidence id is missing or duplicated")
        seen_evidence_ids.add(evidence_id)
        body = page_texts.get(evidence_id)
        if not isinstance(body, str) or not body:
            raise ClaimAdapterError("evidence page text is missing")
        raw_claim_ids = row.get("claim_ids")
        if (not isinstance(raw_claim_ids, list) or not raw_claim_ids or
                any(not isinstance(cid, str) or cid not in id_map for cid in raw_claim_ids) or
                len(raw_claim_ids) != len(set(raw_claim_ids))):
            raise ClaimAdapterError("evidence contains missing, duplicate, or unknown claim ids")
        claim_ids = [id_map[cid] for cid in raw_claim_ids]
        item = dict(row)
        item["claim_ids"] = claim_ids
        item["page_text"] = body
        item["source_id"] = str(item.get("source_id") or "")
        item["url"] = str(item.get("url") or "")
        item["fetched_at"] = str(item.get("fetched_at") or "")
        item["quote"] = str(item.get("quote") or "")
        if not item["source_id"] or not item["url"] or not item["fetched_at"] or not item["quote"]:
            raise ClaimAdapterError("evidence is missing compiler-required fields")
        evidence.append(item)
        evidence_ids.append(evidence_id)

    if not evidence:
        raise ClaimAdapterError("no anchored evidence")
    assessments = {}
    assessor_ids = {}
    fact_status = {}
    propagation_status = {}
    for claim in claims:
        cid = claim["claim_id"]
        assessments[cid] = {
            "statement": "EvidenceSkills 仅提供已读正文中的关系观察，未完成独立事实评估。",
            "supporting_evidence_ids": [],
            "contrary_evidence_ids": [],
            "unresolved_evidence_ids": [eid for eid, item in zip(evidence_ids, evidence)
                                         if cid in item["claim_ids"]],
            "refutation_sufficient": False,
            "refutation_basis_evidence_ids": [],
            "concrete_issue_signal": False,
            "issue_basis_evidence_ids": [],
            "proportionate_review_complete": False,
            "review_scope": "仅使用 EvidenceSkills 本次已读正文；未完成独立复核。",
            "limitations": ["EvidenceSkills 的 supports/refutes/partial 关系不是事实真伪结论。",
                            "尚未完成独立复核与传播证据闭环。"],
        }
        assessor_ids[cid] = "evidence-skills/claim-adapter"
        # Legacy RumorAgent propagation records are not aligned to these claims;
        # never copy a global "completed" search status across a different claim set.
        propagation_status[cid] = "partial"
        # Deliberately partial even when the retrieval loop itself completed:
        # semantic truth assessment is not implemented by this bridge.
        fact_status[cid] = "partial"
    return {"claims": claims, "evidence": evidence,
            "truth_assessments": assessments, "assessor_ids": assessor_ids,
            "fact_search_status": fact_status,
            "propagation_status": propagation_status,
            "force_review_claim_ids": [claim["claim_id"] for claim in claims],
            "adapter_status": "partial_evidence_only"}


def run_adapter(raw_text: str, services: Any, *, cancel_check: Optional[Callable[[], bool]] = None,
                authorized: bool = False) -> Optional[Dict[str, Any]]:
    """Run the bridge only under the caller's public-search/web authorization."""
    if not authorized:
        return None
    skills = None
    try:
        skills = _service_instance(services)
        result = skills.run(str(raw_text), cancel_check=cancel_check,
                            deadline=_deadline(), include_page_text=True)
        pages = getattr(skills, "_transient_page_texts", {})
        # Copy once for compiler validation; the service itself may be a reused
        # singleton, so do not leave fetched page bodies on its instance.
        pages = dict(pages) if isinstance(pages, dict) else {}
        return build_payload(str(raw_text), result, pages)
    except Exception:  # noqa: BLE001
        # Adapter failure must preserve the legacy verify path unchanged.
        return None
    finally:
        if skills is not None:
            try:
                setattr(skills, "_transient_page_texts", {})
            except Exception:  # noqa: BLE001
                pass


__all__ = ["ClaimAdapterError", "build_payload", "run_adapter"]
