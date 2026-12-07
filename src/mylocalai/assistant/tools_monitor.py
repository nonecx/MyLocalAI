# -*- coding: utf-8 -*-
"""领域监测编排（专业用户 B · 阶段 3）：订阅到期跑检 + 变化摘要。

定位：与 batch 同哲学——不是对话工具，是"订阅 → 调度线程/立即运行 → 落库 +
面板呈现"的独立通道。web 层（monitor_api 的路由与调度线程）持有，loop 不感知。

编排契约（run_subscription）：
  1. 授权闸（fail-closed）：外部检索未授权 → 本轮记 blocked、订阅暂停并写明原因，
     **零外发**（与隐私模块既有口径一致）；
  2. 检索：search_all(topic+keywords, k=8, domains=订阅域名)——site: 变体由
     检索层构造（≤3 个），不支持时按实到结果呈现；domain_scope_applied 与
     scope_degraded（变体全空兜底）两个标注都如实写进 run.summary，不谎报"已限定"；
  3. 落库：订阅专属监测档案（input_kind='topic'）证据按批次追加；关注度快照用
     **本次检索结果**现算（estimate_from_search，零额外联网，best-effort）；
  4. 变化摘要（纯函数）：与上一轮的 URL 差集 + E 分首末差，只述事实不外推；
  5. 任何一步失败都记 error 并继续收尾，绝不抛；订阅的 next_run_at 照常推进
     （失败不该让订阅卡死）。

依赖方向：assistant → dossier/retrieval/attention（allowed）。
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

__all__ = ["change_summary", "change_card", "run_subscription", "now_iso"]

#: 每轮检索条数（与 attention 估参的口径一致）
SEARCH_K = 8
#: query 里最多带几个关键词（其余忽略，避免 query 过长被搜索引擎截断）
MAX_QUERY_KEYWORDS = 3


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def change_summary(prev_urls: Optional[List[str]], new_urls: Optional[List[str]],
                   prev_e: Optional[float] = None,
                   new_e: Optional[float] = None) -> Dict[str, Any]:
    """URL 差集 + E 分变化（纯函数、永不抛）。

    只描述事实：新增/消失的 URL 集合与 E 分首末两点之差；不预测、不外推
    （与 attention/trend.py 的"方向只述首末差"同一口径）。
    """
    prev = {str(u).strip().rstrip("/").lower() for u in (prev_urls or []) if str(u).strip()}
    new = {str(u).strip().rstrip("/").lower() for u in (new_urls or []) if str(u).strip()}

    def _num(value: Any) -> Optional[float]:
        try:
            if value is None or isinstance(value, bool):
                return None
            return float(value)
        except (TypeError, ValueError):
            return None

    prev_score, new_score = _num(prev_e), _num(new_e)
    delta = (round(new_score - prev_score, 2)
             if prev_score is not None and new_score is not None else None)
    return {"new_urls": sorted(new - prev), "removed_urls": sorted(prev - new),
            "e_score": new_score, "prev_e_score": prev_score, "e_delta": delta}


def _entry_rows(results: List[Any]) -> List[Dict[str, Any]]:
    """检索结果 → 证据行（与 evidence 收集同一字段口径）。

    兼容两种形状：search_all 返回的 SearchResult 对象（有 to_dict）与测试桩的
    dict。此前只收 dict，真实检索结果因此被整批丢掉——监测面板长期
    "results_count=0 / quality=missing" 的根因之一（P1-8）。
    """
    rows: List[Dict[str, Any]] = []
    for r in results or []:
        if hasattr(r, "to_dict"):
            try:
                r = r.to_dict()
            except Exception:  # noqa: BLE001  转换失败按坏结果跳过，不挡整轮
                continue
        if not isinstance(r, dict):
            continue
        url = str(r.get("url") or "").strip()
        if not url:
            continue
        # P2-11：检索结果常常不带 domain（SearchResult.to_dict 无该键），按 URL
        # 现算，与全库 domain 归一化同口径；取不到主机就空串，不猜。
        domain = str(r.get("domain") or "").strip()
        if not domain:
            try:
                from mylocalai.retrieval.sources import normalize_host
                domain = normalize_host(url)
            except Exception:  # noqa: BLE001  归一化不可用按空口径降级
                domain = ""
        rows.append({
            "url": url,
            "domain": domain,
            "domain_tier": str(r.get("domain_tier") or ""),
            "source_kind": str(r.get("source_kind") or ""),
            "stance": str(r.get("stance") or ""),
            "title": str(r.get("title") or "")[:120],
            "snippet": str(r.get("snippet") or "")[:500],
            "fetched_at": now_iso(),
        })
    return rows


def _attention_snapshot(query: str, results: List[Any]) -> Dict[str, Any]:
    """用本次检索结果现算关注度快照（零额外联网，best-effort；算不出返 {}）。"""
    try:
        from mylocalai.attention import attention as attn
        from mylocalai.attention.estimate import estimate_from_search
        est = estimate_from_search(query, results)
        params, _warnings = attn.load_profile(None)
        detail = attn.score_detail(float(est.x), float(est.y), float(est.z), params)
        return {"x": float(est.x), "y": float(est.y), "z": float(est.z),
                "score": float(detail.get("score", 0.0)),
                "band": str(detail.get("band") or ""),
                "profile": str(detail.get("profile") or attn.DEFAULT_PROFILE),
                "proxy_flags": list(detail.get("proxy_flags") or []),
                "quality": str(est.to_dict().get("quality") or "")}
    except Exception:  # noqa: BLE001  快照是增益面：算不出不挡监测
        return {}


def _query_of(sub: Dict[str, Any]) -> str:
    topic = str(sub.get("topic") or "").strip()
    keywords = [str(k).strip() for k in (sub.get("keywords") or []) if str(k).strip()]
    return " ".join([topic] + keywords[:MAX_QUERY_KEYWORDS]).strip()


#: 0 结果时 quality 的固定口径（取自检索层 status 的真实取值，不另造原因）。
#: 值同时是 summary["quality"] 的取值：empty/no_sources/all_blocked/all_failed；
#: 授权闸与检索异常路径用 blocked / error。
_QUALITY_TEXT = {
    "empty": "检索源正常返回，但没有命中结果（不等于没有相关发现）",
    "no_sources": "没有可用检索源（未配置结构化源，或网页解析源全部失败）",
    "all_blocked": "全部检索源被反爬拦截，本轮没拿到结果（不等于没有相关发现）",
    "all_failed": "检索源全部失败（网络/解析错误），本轮没拿到结果",
    "blocked": "外部检索未授权，本轮零外发",
    "error": "检索过程出错，本轮没拿到结果",
}


def zero_result_quality(payload: Dict[str, Any]) -> tuple:
    """0 条结果 → (quality, 中文原因)，两者都来自本轮真实状态（P1-8）。

    优先用检索层返回的 status 与 degraded_reason；检索层没给细分状态
    （旧装配/测试桩）时只能说"确实 0 条"，
    如实标注"未提供细分原因"，不猜"被拦/源不可用"。
    """
    status = str((payload or {}).get("status") or "").strip()
    reason = str((payload or {}).get("degraded_reason") or "").strip()
    if status in _QUALITY_TEXT:
        return status, reason or _QUALITY_TEXT[status]
    return "empty", reason or "检索返回 0 条结果（检索层未提供细分原因）"


def _advance(store: Any, sub_id: int, sub: Dict[str, Any], status: str) -> None:
    """推进 last_run_at / next_run_at 与终态标注（失败也不卡死订阅；best-effort）。

    不隐式恢复启用（R8）：enabled=0（授权闸暂停等）的订阅保持暂停与暂停原因，
    由用户显式"恢复"操作解，避免"跑一次→恢复→下一轮又暂停"的抖动；
    enabled=1 时照旧清空 paused_reason。
    """
    try:
        frequency = int(sub.get("frequency_s") or 3600)
        next_at = (datetime.now().astimezone() + timedelta(seconds=max(300, frequency)))
        fields: Dict[str, Any] = dict(
            last_run_at=now_iso(),
            next_run_at=next_at.isoformat(timespec="seconds"),
            last_status=status)
        if sub.get("enabled"):
            fields["enabled"] = 1
            fields["paused_reason"] = ""
        # enabled=0：不写 enabled/paused_reason，保持暂停现场
        store.update_subscription(int(sub_id), **fields)
    except Exception:  # noqa: BLE001  推进失败不挡收尾
        pass


def change_card(sub: Dict[str, Any], run: Dict[str, Any]) -> Dict[str, Any]:
    """一次运行 → monitor_change 卡片载荷（前端面板渲染；字段口径见 batch 卡）。"""
    summary = run.get("summary") if isinstance(run.get("summary"), dict) else {}
    return {
        "card_type": "monitor_change",
        "subscription_id": int(sub.get("id", 0)),
        "topic": str(sub.get("topic") or ""),
        "run_id": int(run.get("id", 0)),
        "status": str(run.get("status") or ""),
        "results_count": int(run.get("results_count") or 0),
        "new_count": int(run.get("new_count") or 0),
        "new_urls": list(summary.get("new_urls") or []),
        "removed_urls": list(summary.get("removed_urls") or []),
        "e_score": summary.get("e_score"),
        "prev_e_score": summary.get("prev_e_score"),
        "e_delta": summary.get("e_delta"),
        # P1-8：0 结果时的可诊断口径（quality 是封闭枚举，quality_reason 是中文
        # 原因）；非 0 轮次里 quality 是检索快照质量，quality_reason 通常为空。
        "quality": str(summary.get("quality") or ""),
        "quality_reason": str(summary.get("quality_reason") or ""),
        "as_of": str(run.get("finished_at") or ""),
        "error": str(run.get("error") or ""),
    }


def run_subscription(store: Any, sub: Dict[str, Any], dossiers: Any,
                     events: Any = None,
                     cancel_check: Optional[Callable[[], bool]] = None,
                     run_id: Optional[int] = None,
                     started_at: Optional[str] = None) -> Dict[str, Any]:
    """跑一轮监测：授权闸 → 检索 → 落库 → 变化摘要 → 运行记录。永不抛。

    run_id（可选）：调用方预建的 subscription_runs 行 id——run-now 需要响应体
    立即带 run_id，先建行再交给本函数执行；缺省自建一行（调度线程路径）。
    started_at（可选，P2-10）：本轮**实际触发时刻**（run-now 请求到达 / 调度
    tick 开始）的 ISO 时间串，写进 subscription_runs.started_at；缺省取建行
    时刻（直接调用路径与旧行为一致）。
    """
    if run_id is None:
        run_id = store.start_run(int(sub["id"]), started_at=started_at)
    else:
        run_id = int(run_id)
    try:
        store.mark_running(int(sub["id"]))   # R2：起跑即置 running（调度路径同口径）
    except Exception:  # noqa: BLE001  标注失败不挡运行；终态仍由收尾写
        pass
    out: Dict[str, Any] = {"run_id": run_id, "status": "error", "results_count": 0,
                           "new_count": 0, "summary": {}}

    def emit(name: str, **payload: Any) -> None:
        if events is None:
            return
        try:
            events.emit(name, **payload)
        except Exception:  # noqa: BLE001  事件失败不挡监测
            pass

    def cancelled() -> bool:
        try:
            return bool(cancel_check()) if cancel_check is not None else False
        except Exception:  # noqa: BLE001
            return False

    # ① 授权闸（fail-closed）：未授权零外发
    try:
        from mylocalai.core.privacy import load_preferences
        prefs = load_preferences()
    except Exception:  # noqa: BLE001  偏好读失败按未授权处理（保守）
        prefs = None
    if prefs is None or not prefs.external_allowed("public-search"):
        reason = "外部检索未授权（设置 → 隐私与授权 → 外部处理），订阅已暂停"
        store.finish_run(run_id, "blocked", error=reason)
        store.update_subscription(int(sub["id"]), last_status="blocked",
                                  paused_reason=reason, enabled=0)
        out["status"] = "blocked"
        out["summary"] = {"reason": reason, "quality": "blocked",
                          "quality_reason": reason}
        emit("error", code="blocked", recoverable=True, message=reason)
        return out

    query = _query_of(sub)
    if not query:
        reason = "订阅主题为空"
        store.finish_run(run_id, "error", error=reason)
        store.update_subscription(int(sub["id"]), last_status="error",
                                  paused_reason=reason)
        out["status"] = "error"
        out["summary"] = {"reason": reason, "quality": "error",
                          "quality_reason": reason}
        return out

    # ② 检索（site: 变体由检索层构造；失败按 error 收尾但推进 next_run_at）
    try:
        from mylocalai.retrieval.search import search_all
        payload = search_all(query, k=SEARCH_K,
                             domains=list(sub.get("domains") or []))
    except Exception as exc:  # noqa: BLE001  检索炸了记 error，不抛
        error = f"{type(exc).__name__}: {exc}"
        store.finish_run(run_id, "error", error=error)
        _advance(store, int(sub["id"]), sub, "error")
        out["status"] = "error"
        out["summary"] = {"reason": error, "quality": "error",
                          "quality_reason": error}
        return out
    # 真实 search_all 的 results 是 SearchResult 对象（带 to_dict），测试桩给 dict；
    # 两种都收，别把真实检索结果整批过滤掉（P1-8 的 0 结果根因之一）。
    results = [r for r in (payload.get("results") or [])
               if isinstance(r, dict) or hasattr(r, "to_dict")]
    if payload.get("blocked"):
        reason = "检索层未授权（external_processing_not_authorized）"
        store.finish_run(run_id, "blocked", error=reason)
        store.update_subscription(int(sub["id"]), last_status="blocked",
                                  paused_reason=reason, enabled=0)
        out["status"] = "blocked"
        out["summary"] = {"reason": reason, "quality": "blocked",
                          "quality_reason": reason}
        return out

    # ③ 落库：监测档案 + 证据批次 + 关注度快照（best-effort）
    profile_id = store.subscription_profile_id(int(sub["id"]))
    dossier_id = sub.get("dossier_id")
    if dossier_id is None:
        try:
            # BUG-05/27：订阅主题以 claim_excerpt 落库是**短元数据**（主题，不是
            # 原文正文）——用于列表/标题识别与去重，即使 raw-input 关闭也保留；
            # 设置/帮助文案须明确"主题 ≠ 原文正文"。正文本身（证据 snippet）走
            # external-cache 开关与保留期，见下面的 add_evidence。
            dossier_id = dossiers.start_dossier(query, title=str(sub.get("topic") or "")[:24],
                                                input_kind="topic",
                                                claim_excerpt=str(sub.get("topic") or "")[:120],
                                                profile_id=profile_id)
        except Exception:  # noqa: BLE001  建档失败不挡检索结果呈现
            dossier_id = None
        if dossier_id is not None:
            try:
                store.update_subscription(int(sub["id"]), dossier_id=int(dossier_id))
            except Exception:  # noqa: BLE001
                pass
    rows = _entry_rows(results)
    batch = 1
    if dossier_id is not None and rows:
        try:
            prev = dossiers.store.evidence(int(dossier_id))
            batch = (max(int(r.get("batch", 1)) for r in prev) + 1) if prev else 1
            # BUG-02：证据写入显式按 external-cache 开关与保留期落库（此前走
            # add_evidence 的默认值 save_external_cache=True、无到期时间，关闭
            # 开关也照样存正文、且清理永远命中不到）。关闭时 snippet 为空，
            # URL/标题/立场等必要短元数据保留（产品决策 0.2）。
            cache_allowed = bool(prefs.cache_allowed())
            dossiers.store.add_evidence(
                int(dossier_id), batch, rows,
                save_external_cache=cache_allowed,
                cache_retention_days=(prefs.retention_days("external_cache")
                                      if cache_allowed else None))
        except Exception:  # noqa: BLE001  证据落库失败不挡运行记录
            pass
    snapshot = _attention_snapshot(query, results)
    if dossier_id is not None and snapshot:
        try:
            dossiers.record_heat(int(dossier_id), snapshot)
        except Exception:  # noqa: BLE001  快照是增益面（含保存开关未开的 PermissionError）
            pass

    # ④ 变化摘要（与上一轮比）
    prev_runs = store.runs(int(sub["id"]), limit=2)
    prev_run = next((r for r in prev_runs if int(r.get("id", 0)) != run_id), None)
    prev_summary = (prev_run or {}).get("summary") if isinstance(prev_run, dict) else {}
    prev_urls = list((prev_summary or {}).get("urls") or [])
    prev_e = (prev_summary or {}).get("e_score") if isinstance(prev_summary, dict) else None
    urls = [str(r.get("url") or "") for r in rows]
    summary = change_summary(prev_urls, urls, prev_e=prev_e,
                             new_e=snapshot.get("score") if snapshot else None)
    summary["urls"] = urls
    summary["batch"] = batch
    summary["dossier_id"] = int(dossier_id) if dossier_id is not None else None
    summary["domain_scope_applied"] = bool(payload.get("domain_scope_applied"))
    # R9：site: 变体全空兜底时检索层标 scope_degraded=True，两个标注都进
    # run.summary，如实呈现"这一轮没限定住"，不谎报已限定。
    summary["scope_degraded"] = bool(payload.get("scope_degraded"))
    summary["quality"] = str(snapshot.get("quality") or "") if snapshot else ""
    # P1-8（fix-b 分支）与 UX R3-10（主线）合并：0 结果时用检索层真实状态给出
    # quality/quality_reason（empty/no_sources/all_blocked/all_failed），同时保留
    # results_note 供既有叙述展示；非 0 路径口径不变。
    if not rows:
        summary["quality"], summary["quality_reason"] = zero_result_quality(payload)
        summary["results_note"] = str(summary["quality_reason"] or _results_note(0))
    else:
        summary["results_note"] = ""

    new_count = len(summary["new_urls"])
    status = "ok" if not cancelled() else "partial"
    store.finish_run(run_id, status, results_count=len(rows), new_count=new_count,
                     summary=summary)
    # next_run_at 照常推进（失败也不卡死订阅）；恢复启用与清暂停原因
    _advance(store, int(sub["id"]), sub, status)
    out.update({"status": status, "results_count": len(rows), "new_count": new_count,
                "summary": summary})
    card = change_card({**sub, "id": int(sub["id"])},
                       {"id": run_id, "status": status, "results_count": len(rows),
                        "new_count": new_count, "summary": summary,
                        "finished_at": now_iso()})
    emit("card", **card)
    emit("narrative", delta=_narrative(card))
    emit("done", run_id=run_id)
    return out


def _results_note(results_count: int) -> str:
    """0 结果的可诊断原因（UX 第一/二/三轮反复报告：run status=ok 但 0 条、
    quality=missing，用户看不出"没抓到/被拦/关键词太窄"）。只解释事实，不猜真假。
    """
    if int(results_count or 0) > 0:
        return ""
    return ("本轮 0 结果：可能是检索源限流/不可用、关键词或域名范围过窄、"
            "或该话题暂无新内容；可稍后重试或放宽关键词/域名范围后再看。")


def _narrative(card: Dict[str, Any]) -> str:
    """一轮监测的一句话收尾（模板拼接，零 LLM）。"""
    parts = [f"「{card.get('topic') or ''}」本轮检到 {card.get('results_count', 0)} 条，"
             f"新增 {card.get('new_count', 0)} 条"]
    if card.get("e_score") is not None:
        parts.append(f"关注度 E={card['e_score']}")
    if card.get("new_urls"):
        parts.append("最新一条：" + str(card["new_urls"][0])[:80])
    summary = card.get("summary") if isinstance(card.get("summary"), dict) else {}
    note = str(summary.get("results_note") or "")
    if note and not card.get("results_count"):
        parts.append(note)
    return "；".join(parts) + "。只述检索结果，不判定真假。"
