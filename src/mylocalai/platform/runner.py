# -*- coding: utf-8 -*-
"""巡检编排（platform/runner.py）：发现 → 去重 → 初筛 → 深查 → 风险分级 → 落库 → 报告。

两阶段成本控制（计划 §5）：
  阶段一（轻，每候选）：多源发现 → URL/指纹去重 → 话题热度估计（零额外检索）
    → 话术特征本地初扫（零 LLM）→ 不过门槛只登记不深查；
  阶段二（重，预算封顶）：过门槛的候选跑 RumorAgent 全链路查验 → 经
    DossierService 建档（input_kind='topic'）→ verdict 回填信息流条目。

隐私与降级（fail-closed，与助手核心同一文化）：
  - 外部检索/抓取未授权（external_allowed("public-search")）→ 整次巡检跳过
    （status=skipped + 明确原因），不外发、不落库、不静默；
  - 授权实时（BUG-04）：privacy= 未注入时每轮 scan 现取 current_preferences()，
    并在每个 provider 发现/深查真正外发前再次核验；中途撤权立即停止后续外发
    （已完成条目保留）；偏好读取/求值异常一律拒绝本轮（fail-closed），
    绝不沿用构造时快照；
  - 结果保存未启用（result_allowed）→ 条目只进当次返回、不写库；档案由
    DossierService 自行门控（start_dossier 返 None）；
  - LLM 不可用/查验失败 → 条目保留、status=verify_failed，风险只由热度与
    来源推导，**不编 verdict**；
  - 预算耗尽/取消 → 停止开新深查，已完成条目保留，scan 记 partial/cancelled。

依赖方向：platform → {retrieval, attention, rumor, dossier, core}；引擎与档案
服务一律经构造函数注入（测试可换 stub），本模块自身不 import web/assistant。
领域线程（platform.domains：监控词 → 领域判定与检索提示）同样可注入、缺省
惰性 import；模块缺失/解析失败 → 无领域模式（domain=""）继续巡检，不静默。

报告阶段（platform.report：巡检收尾后跑一次，契约冻结的三段式）：
   status 定稿后、scan_runs 落账前调用 PatrolReport.build()——纯代码汇总
   （计数/分布/环比，零 LLM）+ LLM 一次调用（只做语言组织与逻辑判断）+ 代码
   校验器（安全闸/截断/白名单）。报告是增益面：技能不可用/LLM 失败/落库
   失败都只落 warning 与 payload 里的 llm_status/gaps，scan 状态与返回绝不
   被拖累（skipped 与"无监控词"两条早退路径没有可汇总的一轮，不产报告）。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from mylocalai.core.privacy import PrivacyPreferences, current_preferences
from mylocalai.dossier.service import DossierService
from mylocalai.platform.candidates import (FeedCandidate, dedup_candidates,
                                           near_duplicate)
from mylocalai.platform.heat import estimate_heat
from mylocalai.platform.risk import assess_spread_risk
from mylocalai.platform.sources import SEARCH_PROVIDER_ID, build_providers
from mylocalai.platform.store import PlatformStore

# W4（heat.py）提供有符号环比与增长状态；在其落盘前的过渡窗口按契约口径
# 本地兜底，W4 落盘后 import 成功即自动改用真实现（不在本模块另立口径）。
try:
    from mylocalai.platform.heat import growth_state, signed_change
except ImportError:  # pragma: no cover - 过渡兜底
    def signed_change(new: Any, old: Any) -> Optional[float]:
        """(new-old)/old；old 为 None/0/非法/非有限或 new 非法 → None。"""
        a, b = _finite_number(new), _finite_number(old)
        if a is None or b is None or b == 0:
            return None
        return (a - b) / b

    def growth_state(new: Any, old: Any) -> str:
        """no_baseline（old 缺失/0）/ flat / up / down / unknown（new 缺失/非法）。"""
        a, b = _finite_number(new), _finite_number(old)
        if b is None or b == 0:
            return "no_baseline"
        if a is None:
            return "unknown"
        if a > b:
            return "up"
        if a < b:
            return "down"
        return "flat"

__all__ = ["PlatformRunner", "AGENT_MAX_CHARS"]

#: 深查喂给 RumorAgent 的文本上限（标题+摘要，4000 足够，别烧配额）。
AGENT_MAX_CHARS = 4000

#: 巡查进度阶段 → 中文标签（后端给主标签；前端只做缺省映射兜底）。
PROGRESS_STAGE_LABELS: Dict[str, str] = {
    "preparing": "准备巡查",
    "collecting": "采集与初筛",
    "verifying": "深查",
    "reporting": "正在生成巡查报告",
    "finishing": "收尾",
}

#: 进度百分比区间：准备 0–5、采集+深查 5–90（按话题/候选真实推进）、
#: 报告 90–94（报告阶段可能长达 1 小时，进度不按时间伪造）、收尾 94–100。
_PROGRESS_PREPARE_END = 5.0
_PROGRESS_REPORT_START = 90.0
_PROGRESS_REPORT_DONE = 94.0
_PROGRESS_FINISH_START = 96.0
_PROGRESS_DONE = 100.0
_SCAN_STATUS_LABELS = {"completed": "完成", "partial": "部分完成",
                       "cancelled": "已取消", "skipped": "已跳过", "failed": "失败"}

#: domains 注入点"未设置"哨兵（None 是合法注入值=显式不要领域模式，
#: 用哨兵区分"没传"与"传了 None"）。
_DOMAINS_UNSET = object()

#: report 注入点"未设置"哨兵（同上：None = 显式不要报告阶段，
#: 哨兵区分"没传"与"传了 None"——没传才走惰性装配）。
_REPORT_UNSET = object()


class _ExternalProcessingRevoked(RuntimeError):
    """巡检中途撤权：停止后续外发；已完成条目的结果保留、不回滚。"""


class _ProgressEmitter:
    """巡查进度发射器：安全调用可选回调，percent 单调不降并夹到 0–100。

    进度只是增益面：回调缺失/不可调用/抛异常都不影响巡查，事件 dict 每次新建，
    不把内部可变状态暴露给回调。
    """

    def __init__(self, callback: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        self._callback = callback if callable(callback) else None
        self._last = -1.0

    def emit(self, stage: str, detail: str = "", percent: float = 0.0,
             *, label: str = "", **fields: Any) -> None:
        if self._callback is None:
            return
        try:
            value = float(percent)
        except (TypeError, ValueError):
            value = max(0.0, self._last)
        if value != value:                       # NaN
            value = max(0.0, self._last)
        value = max(0.0, min(100.0, value))
        if value < self._last:
            value = self._last
        self._last = value
        event: Dict[str, Any] = {
            "stage": str(stage),
            "label": str(label or PROGRESS_STAGE_LABELS.get(stage, stage)),
            "detail": str(detail or ""),
            "percent": round(value, 1),
        }
        for key, val in fields.items():
            if val is not None:
                event[key] = val
        try:
            self._callback(event)
        except Exception:  # noqa: BLE001  进度回调抛异常绝不能拖垮巡查
            pass


class PlatformRunner:
    """一次巡检的编排门面。所有重依赖可注入；缺省惰性装配真实引擎。"""

    def __init__(self, *, store: Optional[PlatformStore] = None,
                 rules: Optional[Dict[str, Any]] = None,
                 privacy: Optional[PrivacyPreferences] = None,
                 dossiers: Optional[DossierService] = None,
                 providers: Optional[List[Any]] = None,
                 agent: Any = None,
                 domains: Any = None,
                 report: Any = None) -> None:
        from mylocalai.platform.rules import load_rules
        self.store = store or PlatformStore()
        loaded, self.rule_warnings = load_rules()
        self.rules = rules if rules is not None else loaded
        # 隐私偏好新鲜度（BUG-04）：privacy= 是调用方显式注入的快照/测试替身
        # （传入即恒用注入值）；未注入时，每个决策点现取 current_preferences()，
        # 绝不只在构造时读一次——scheduler 长期复用同一个 Runner，撤权必须对
        # 下一轮立即生效。self.privacy 只是"本轮快照"的发布点，scan() 每轮刷新。
        self._privacy_override = privacy
        # 兼容读取用：构造时发布一份快照（旧调用方可能读 runner.privacy），但
        # 授权判据不在构造期固定——每轮/每个外发点都用 _current_privacy() 现取。
        self.privacy = privacy if privacy is not None else current_preferences()
        self.dossiers = dossiers or DossierService(privacy=self._privacy_override)
        self._agent = agent
        # 领域线程（platform.domains）：注入优先；未注入走惰性 import property。
        self._domains = _DOMAINS_UNSET if domains is None else domains
        # 报告技能（platform.report）：注入优先；未注入走惰性 import（_get_report）。
        self._report = _REPORT_UNSET if report is None else report
        # store 是否已收 topic_domain 落库字段（数据层 v7 落地前的过渡检测：
        # 未落地时不传该字段，巡检其余流程不变；落地后自动带上）。
        self._feed_topic_domain = _feed_store_supports_topic_domain(self.store)
        if providers is not None:
            self.providers = list(providers)
        else:
            self.providers, w = build_providers(self.rules, store=self.store)
            self.rule_warnings.extend(w)

    # ---- 实时授权（BUG-04：每轮刷新 + 外发前复核 + 读取异常 fail-closed）----

    def _current_privacy(self) -> PrivacyPreferences:
        """当前偏好快照：注入优先（测试替身/显式快照），否则现取。

        用 core.privacy.current_preferences()（按文件签名缓存），避免构造期
        一次性快照导致撤权/授权对后续轮次不生效。
        """
        if self._privacy_override is not None:
            return self._privacy_override
        return current_preferences()

    def _external_authorized_now(self) -> bool:
        """外发前复核：现取偏好判定 public-search 授权；任何读取/求值异常 → 拒绝。"""
        try:
            return bool(self._current_privacy().external_allowed(SEARCH_PROVIDER_ID))
        except Exception:  # noqa: BLE001  偏好读取异常一律拒绝（fail-closed）
            return False

    # ---- 引擎惰性装配（与 web 层 get_rumor_agent 同口径）----

    @property
    def domains(self) -> Any:
        """领域模块（platform.domains）：None 时惰性 import 并缓存；
        import 失败 → None，runner 降级为无领域模式（不重试、不抛）。"""
        if self._domains is _DOMAINS_UNSET:
            try:
                from mylocalai.platform import domains as d
                self._domains = d
            except Exception:  # noqa: BLE001  领域模块缺失/损坏 → 无领域模式
                self._domains = None
        return self._domains

    def _get_agent(self) -> Any:
        if self._agent is None:
            from mylocalai.rumor import RumorAgent
            # 深查单条总时限跟随 rules["deep_verify"]["deadline_s"]（默认 3600s）：
            # RumorAgent 自带 DEFAULT_DEADLINE_S=150s，不再让它在 150s 先掐断。
            deep_rules = self.rules.get("deep_verify") or {}
            try:
                deep_deadline_s = float(deep_rules.get("deadline_s", 3600))
            except (TypeError, ValueError):
                deep_deadline_s = 3600.0
            if deep_deadline_s <= 0:
                deep_deadline_s = 3600.0
            self._agent = RumorAgent(
                max_chars=AGENT_MAX_CHARS,
                deadline_s=deep_deadline_s,
                funcs={
                    "emotion": _lazy("mylocalai.classic.language", "analyze_emotion"),
                    "aggression": _lazy("mylocalai.classic.language", "analyze_aggression"),
                    "logic": _lazy("mylocalai.classic.logic", "analyze_logic"),
                },
            )
        return self._agent

    def _get_report(self) -> Any:
        """巡检报告技能（platform.report.PatrolReport）惰性装配。

        注入优先；未注入走惰性 import 并缓存（与 domains property 同模式）。
        import 失败（模块缺失/损坏）→ None：runner 降级为无报告阶段，
        _build_report 据此只留 warning 说明，不重试、不抛（报告是增益面）。
        规则段 rules["report"] 原样传给技能（缺失退技能内置默认，与
        platform/rules.py DEFAULT_RULES["report"] 同值）。
        """
        if self._report is _REPORT_UNSET:
            try:
                from mylocalai.platform.report import PatrolReport
                self._report = PatrolReport(rules=self.rules.get("report") or {})
            except Exception:  # noqa: BLE001  报告模块缺失/损坏 → 无报告阶段
                self._report = None
        return self._report

    def _domain_hints(self, domain: str) -> Optional[List[str]]:
        """领域 → 检索提示（权威站点清单，喂 RumorAgent 的 domain_hints）。
        无领域/领域模块不可用/取提示失败/提示为空 → None（不追加定向检索轮）。"""
        if not domain or self.domains is None:
            return None
        try:
            hints = self.domains.domain_hints(domain)
        except Exception:  # noqa: BLE001  提示缺失不该让深查失败
            return None
        return list(hints) if hints else None

    def _verify_state(self, text: str, hints: Optional[List[str]], agent: Any,
                      marker_result: Optional[Dict[str, Any]] = None) -> Any:
        """创建 RumorAgent 共享 AnalysisState，保留 agent 的组件/回调/画像注入。

        状态文本按与 RumorAgent.analyze 相同的 sanitize/strip/截断口径准备；
        marker_result 是初筛中已经算过的本地结果，复用它避免重复扫描。
        """
        from mylocalai.rumor.state import AnalysisState
        from mylocalai.util.text_safety import sanitize_text

        clean = sanitize_text(str(text or "")).strip()[:AGENT_MAX_CHARS]
        funcs = dict(getattr(agent, "funcs", None) or {})
        if isinstance(marker_result, dict):
            funcs["markers"] = lambda _text, result=marker_result: result
        state = AnalysisState(
            clean, funcs or None,
            on_component_done=getattr(agent, "on_component_done", None),
            source_profile=getattr(agent, "source_profile", None),
            domain_hints=list(hints) if hints else None)
        if isinstance(marker_result, dict):
            # 初筛已经计算了 markers：直接预填 compute-once 缓存，避免 Agent 再算一次。
            state._results["markers"] = marker_result
        return state

    # ---- 监控词解析 ----

    def _resolve_queries(self, explicit: Optional[List[str]],
                         query_ids: Optional[List[int]] = None) -> List[Tuple[int, str]]:
        """解析本轮监控词。

        ``query_ids`` 是已校验的窄范围入口：只读取库内仍存在且启用的
        监控词，绝不调用 ``ensure_watch_query``，避免选中的话题在巡检竞态
        中被删除后又按文本重新创建。未传 ``query_ids`` 时保留旧的文本
        ``queries`` 行为（文本入口仍可为 CLI/兼容调用方创建监控词）。
        """
        cap = max(1, int(self.rules.get("max_queries_per_scan", 5)))
        if query_ids is not None:
            # 选择入口只接受 ID；对不存在/停用的话题静默跳过，API 层在
            # 启动后台线程前会把它们分别呈现为 400/409。若巡检开始后
            # 话题被停用/删除，这里同样 fail-safe 地不外发、不重建。
            wanted: List[int] = []
            for raw_id in query_ids:
                try:
                    query_id = int(raw_id)
                except (TypeError, ValueError):
                    continue
                if query_id <= 0 or query_id in wanted:
                    continue
                wanted.append(query_id)
                if len(wanted) >= cap:
                    break
            if not wanted:
                return []
            rows = self.store.list_watch_queries(enabled_only=True)
            by_id: Dict[int, Dict[str, Any]] = {}
            for row in rows:
                try:
                    by_id[int(row["id"])] = row
                except (KeyError, TypeError, ValueError):
                    continue
            out: List[Tuple[int, str]] = []
            for query_id in wanted:
                row = by_id.get(query_id)
                query = str((row or {}).get("query") or "").strip()
                if query:
                    out.append((query_id, query))
            return out
        if explicit:
            out: List[Tuple[int, str]] = []
            seen = set()
            for q in explicit:
                q = str(q or "").strip()
                if not q or q in seen:
                    continue
                seen.add(q)
                out.append((self.store.ensure_watch_query(q), q))
                if len(out) >= cap:
                    break
            return out
        rows = self.store.list_watch_queries(enabled_only=True)
        if not rows:
            for seed in self.rules.get("watch_queries") or []:
                if isinstance(seed, dict) and seed.get("enabled", True):
                    self.store.ensure_watch_query(str(seed.get("query") or ""))
                elif isinstance(seed, str):
                    self.store.ensure_watch_query(seed)
            rows = self.store.list_watch_queries(enabled_only=True)
        return [(int(r["id"]), str(r["query"])) for r in rows[:cap]]

    # ---- 主流程 ----

    def scan(self, *, queries: Optional[List[str]] = None,
             query_ids: Optional[List[int]] = None,
             cancel_check: Optional[Callable[[], bool]] = None,
             unlimited_deep_verify: bool = False,
             progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
             ) -> Dict[str, Any]:
        """跑一次巡检。**绝不抛异常**：任何失败都落成 scan 状态与 summary 字段。

        ``query_ids`` 用于只巡查指定的启用话题，优先于旧的文本
        ``queries`` 入口。默认不传仍巡查全部启用话题。

        ``progress_cb`` 可选：按真实执行节点收到
        ``{stage,label,detail,percent,query?,query_index?,query_total?,
        candidate_index?,candidate_total?}`` 事件；percent 单调不降 0–100。
        回调异常一律吞掉，绝不影响巡查结果。
        """
        started = time.perf_counter()
        progress = _ProgressEmitter(progress_cb)
        progress.emit("preparing", "正在读取授权与监控话题…", 0.0)
        scan_deadline_s = _nonnegative_float(
            self.rules.get("scan_deadline_s", 3600), 3600)
        scan_deadline_at = (time.monotonic() + scan_deadline_s
                            if scan_deadline_s > 0 else None)
        summary: Dict[str, Any] = {
            "scan_id": None, "status": "failed", "queries": [],
            "counters": {"queries": 0, "candidates": 0, "verified": 0,
                         "deduped": 0, "degraded": 0,
                         # 候选漏斗（P0/P1）：命中 / 跨轮已见 / 新增落库 /
                         # 批内 URL 去重 / 批内指纹去重。
                         "candidate_hits": 0, "existing_url_hits": 0,
                         "new_candidates": 0, "batch_url_deduped": 0,
                         "fingerprint_deduped": 0},
            "entries": [], "failures": [], "error": "",
            "warnings": list(self.rule_warnings),
        }
        scan_id: Optional[int] = None
        try:
            scan_id = self.store.start_scan_run()
            summary["scan_id"] = scan_id
        except Exception:  # noqa: BLE001  连 scan 记录都写不了也只影响记账
            summary["warnings"].append("scan_runs 记录失败（store_error）")

        # 每轮刷新偏好（BUG-04）：把本轮快照发布到 self.privacy，后续子方法
        # （结果保存门控/建档门控）与外部授权判据用同一份；读取/求值异常一律
        # 拒绝本轮（fail-closed），不沿用构造时快照、不默认放行。
        try:
            privacy = self._current_privacy()
            persist = bool(privacy.result_allowed())
            external_allowed = bool(privacy.external_allowed(SEARCH_PROVIDER_ID))
        except Exception:  # noqa: BLE001  偏好读取异常 → 拒绝本轮外发
            summary["status"] = "skipped"
            summary["error"] = "privacy_check_failed"
            summary["warnings"].append("偏好读取失败（privacy_check_failed）：本轮拒绝外发")
            progress.emit("finishing", "本轮巡查已跳过：偏好读取失败，拒绝外发", _PROGRESS_DONE)
            self._finish(scan_id, summary, started)
            return summary
        self.privacy = privacy
        if not persist:
            summary["warnings"].append("核查结果保存未启用：本次巡检结果只进当次返回，不落库")

        # 外部授权门：搜索与 RSS 抓取都算外发，未授权整次跳过（fail-closed）
        if not external_allowed:
            summary["status"] = "skipped"
            summary["error"] = "external_processing_not_authorized"
            progress.emit("finishing", "本轮巡查已跳过：外部检索未授权", _PROGRESS_DONE)
            self._finish(scan_id, summary, started)
            return summary

        resolved = self._resolve_queries(queries, query_ids=query_ids)
        if not resolved:
            summary["status"] = "completed"
            summary["warnings"].append("没有启用中的监控词（可在平台页添加）")
            progress.emit("finishing", "本轮巡查结束：没有启用中的监控话题", _PROGRESS_DONE)
            self._finish(scan_id, summary, started)
            return summary
        summary["counters"]["queries"] = len(resolved)
        query_total = len(resolved)
        progress.emit("preparing",
                      f"准备完成：共 {query_total} 个监控话题，开始采集与初筛",
                      _PROGRESS_PREPARE_END)

        # 整轮巡查使用单调时钟截止点，0 表示不限制。它能阻止启动新的 query、
        # provider、candidate 与深查，并夹紧本模块 RSS/page 的 socket timeout；
        # 已经进入的 search_all/任意自定义同步 provider 不能被 Python 强行中断。
        state = {"verify_left": max(0, int(self.rules.get("deep_verify", {})
                                            .get("max_per_scan", 3))),
                 "deadline_at": scan_deadline_at,
                 "deadline_exhausted": False,
                 "unlimited_deep_verify": bool(unlimited_deep_verify)}
        cancelled = False
        revoked = False
        scope_s = (0.0 if unlimited_deep_verify else _nonnegative_float(
            self.rules.get("deep_verify", {}).get("deadline_s", 3600), 3600))
        if scan_deadline_at is not None and not unlimited_deep_verify:
            scan_left = max(0.0, scan_deadline_at - time.monotonic())
            scope_s = min(scope_s, scan_left) if scope_s > 0 else scan_left
        from mylocalai.llm import llm_cache
        with llm_cache.deadline_scope(scope_s if scope_s > 0 else None):
            slot_size = (_PROGRESS_REPORT_START - _PROGRESS_PREPARE_END) / query_total
            for q_index, (query_id, query) in enumerate(resolved, 1):
                if _cancelled(cancel_check):
                    cancelled = True
                    break
                if _deadline_expired(state) and not unlimited_deep_verify:
                    state["deadline_exhausted"] = True
                    break
                slot_base = _PROGRESS_PREPARE_END + (q_index - 1) * slot_size
                progress.emit("collecting",
                              f"正在检索第 {q_index}/{query_total} 个话题「{query}」…",
                              slot_base + slot_size * 0.02,
                              query=query, query_index=q_index,
                              query_total=query_total)
                progress_ctx = {
                    "emit": progress.emit, "query": query,
                    "query_index": q_index, "query_total": query_total,
                    "slot_base": slot_base, "slot_size": slot_size,
                }
                try:
                    if self._scan_query(query_id, query, summary, persist, state,
                                        cancel_check, progress=progress_ctx):
                        cancelled = True     # 候选循环里取消：已完成的条目保留
                        break
                except _ExternalProcessingRevoked:
                    # 中途撤权：立即停止后续外发，不再开新的 provider/深查请求。
                    revoked = True
                    break
                except Exception:  # noqa: BLE001  单条监控词失败不拖垮整次巡检
                    summary["counters"]["degraded"] += 1
                    _record_failure(summary, "query", "query_processing_failed",
                                    query_id=query_id)
                if state.get("deadline_exhausted"):
                    break

        if state.get("deadline_exhausted"):
            _record_failure(summary, "scan", "scan_deadline_exhausted")

        if revoked:
            summary["status"] = "partial" if summary["entries"] else "skipped"
            summary["error"] = "external_processing_not_authorized"
            summary["warnings"].append("巡检中途撤权：已停止后续外发（已完成条目保留）")
        elif cancelled:
            summary["status"] = "cancelled"
            summary["error"] = "已取消（用户中断）"
        elif state.get("deadline_exhausted") or summary["counters"]["degraded"] or any(
                entry.get("status") == "verify_failed"
                or entry.get("deep_status") in ("degraded", "deadline_exhausted")
                for entry in summary["entries"]):
            # completed 表示完整成功；已有可用条目不应掩盖任一阶段的降级。
            summary["status"] = "partial"
        else:
            summary["status"] = "completed"
        # 报告阶段：status 定稿后才生成（scan_status 要如实进 payload）。
        # 增益面——任何失败只落 warning，不影响下面落账与返回。
        progress.emit("reporting",
                      "模型正在整理本轮叙述、发现与六类分析（最长约 1 小时）…",
                       _PROGRESS_REPORT_START)
        self._build_report(summary, scan_id, persist, cancel_check,
                           unlimited_deadline=bool(unlimited_deep_verify))
        report_obj = summary.get("report")
        report_status = (str(report_obj.get("llm_status") or "")
                         if isinstance(report_obj, dict) else "")
        progress.emit("reporting",
                      ("报告已生成，正在收尾…" if report_status == "ok"
                       else f"报告阶段结束（{report_status or '未生成'}），正在收尾…"),
                      _PROGRESS_REPORT_DONE)
        progress.emit("finishing", "正在落库巡检记录并收尾…", _PROGRESS_FINISH_START)
        self._finish(scan_id, summary, started)
        status_label = _SCAN_STATUS_LABELS.get(str(summary.get("status") or ""),
                                               str(summary.get("status") or "结束"))
        progress.emit("finishing", f"巡查结束（{status_label}）", _PROGRESS_DONE)
        return summary

    # ---- 单监控词 ----

    def _scan_query(self, query_id: int, query: str, summary: Dict[str, Any],
                    persist: bool, state: Dict[str, int],
                    cancel_check: Optional[Callable[[], bool]],
                    progress: Optional[Dict[str, Any]] = None) -> bool:
        """处理一条监控词。返回 True 表示处理途中被取消（已完成的条目已保留）。"""
        pctx = progress or {}
        emit = pctx.get("emit")
        q_index = int(pctx.get("query_index") or 0)
        q_total = int(pctx.get("query_total") or 0)
        slot_base = float(pctx.get("slot_base") or 0.0)
        slot_size = float(pctx.get("slot_size") or 0.0)
        k = max(1, int(self.rules.get("max_candidates_per_query", 8)))
        # 领域解析在候选循环前：读监控词整行（用户手设领域 + 推断缓存），
        # 经 domains.resolve_domain 走「user > 缓存(TTL) > 文本分类 > 历史 > none」链。
        row = self._watch_query_row(query_id)
        domain, domain_source = self._resolve_domain(query, row, summary)
        raw: List[FeedCandidate] = []
        for provider in self.providers:
            if _deadline_expired(state):
                state["deadline_exhausted"] = True
                break
            # 实际外发前复核（BUG-04）：每轮/每个 provider 前现取授权；
            # 撤权后不再开新请求，已完成的条目保留。
            if not self._external_authorized_now():
                raise _ExternalProcessingRevoked()
            from contextlib import nullcontext
            try:
                from mylocalai.platform.sources import discovery_deadline
                provider_scope = discovery_deadline(state.get("deadline_at"))
            except Exception:  # pragma: no cover - defensive import fallback
                provider_scope = nullcontext()
            with provider_scope:
                res = provider.discover(query, k, query_id=query_id)
            if res.degraded:
                summary["counters"]["degraded"] += 1
                _record_failure(summary, "provider",
                                _stable_error_code(res.error, "provider_degraded"),
                                query_id=query_id,
                                provider=str(getattr(provider, "name", "provider")))
            raw.extend(res.candidates or [])
            if _deadline_expired(state):
                state["deadline_exhausted"] = True
                break
        batch = dedup_candidates(raw)
        # 批内指纹去重：同一事件多家转载只保留第一条（检索排序优先）
        kept: List[FeedCandidate] = []
        threshold = float(self.rules.get("dedup", {}).get("fingerprint_threshold", 0.72))
        for cand in batch:
            if not near_duplicate(cand, kept, threshold):
                kept.append(cand)
        candidate_total = len(kept)
        if emit:
            emit("collecting",
                 f"第 {q_index}/{q_total} 个话题「{query}」初筛得到 {candidate_total} 条候选",
                 slot_base + slot_size * 0.22,
                 query=query, query_index=q_index, query_total=q_total)

        # 候选漏斗计数（P0/P1）：命中 = 指纹去重后的候选数；新增 = 实际落库/
        # 返回的条目数；跨轮已见 = 命中里 URL 已在库的条数；批内 URL/指纹
        # 去重差额各自记账（candidates 仍是新增落库数，deduped 仍是跨轮 URL 数）。
        summary["counters"]["candidate_hits"] += len(kept)
        summary["counters"]["batch_url_deduped"] += max(0, len(raw) - len(batch))
        summary["counters"]["fingerprint_deduped"] += max(0, len(batch) - len(kept))

        # 深查优先级（P1）：预算有限时先深查 marker 命中 → 权威档（tier_rank 小）
        # → 摘要更长 → 原发现顺序。sorted 稳定，同键保持原序；marker 初扫结果
        # 一并传给 _process_candidate，避免重复扫描。
        from mylocalai.retrieval.sources import tier_rank
        from mylocalai.rumor.patterns import scan_markers
        ordered: List[Tuple[FeedCandidate, Dict[str, Any]]] = [
            (cand, scan_markers(f"{cand.title}\n{cand.snippet}")) for cand in kept]
        ordered.sort(key=lambda pair: (
            0 if pair[1].get("risk_hits") else 1,
            tier_rank(pair[0].domain_tier),
            -len(pair[0].snippet or "")))

        # 话题热度：从本批发现结果估计（零额外检索）；RSS-only 时 x 即批大小
        heat = estimate_heat(query, [c.to_dict() for c in kept])
        e_score = float(heat.get("e") or 0.0) if not heat.get("error") else None
        # 环比基准：W5 latest_e_record_for_query 带回 scan_id/created_at；
        # 老 store 退回 latest_e_for_query（仅 e_score，基准元数据为 None）。
        baseline = self._latest_e_baseline(query_id) if persist else None
        e_prev = _finite_number(baseline.get("e_score")) if baseline else None
        # signed_change：old 缺失/0 → None；有符号小数（可负，risk 用它定向
        # 计增速；None 表示无历史基准）。报告要百分比，故 queries 里 ×100。
        growth = signed_change(e_score, e_prev)
        growth_state_value = growth_state(e_score, e_prev)

        breadth = _breadth_stats(kept)
        e_basis = {"x": heat.get("x"), "y": heat.get("y"), "z": heat.get("z"),
                   "quality": heat.get("quality", "missing"),
                   "estimated": bool(heat.get("estimated", True))}
        query_info: Dict[str, Any] = {
            "id": query_id, "query": query, "e": e_score,
            "quality": heat.get("quality", "missing"),
            "candidates": len(kept), "hits": len(kept),
            "growth": (round(growth * 100.0, 2) if growth is not None else None),
            "growth_state": growth_state_value,
            "baseline_e": e_prev,
            "baseline_scan_id": baseline.get("scan_id") if baseline else None,
            "baseline_at": baseline.get("created_at") if baseline else None,
            "e_basis": e_basis,
            "new_entries": 0, "existing_url_hits": 0,
            "domain": domain, "domain_source": domain_source}
        summary["queries"].append(query_info)

        screen_e = float(self.rules.get("screen", {}).get("heat_screen_e", 40))
        entries_before = len(summary["entries"])
        try:
            for cand_index, (cand, markers) in enumerate(ordered, 1):
                if _cancelled(cancel_check):
                    return True
                if _deadline_expired(state) and not state.get("unlimited_deep_verify"):
                    state["deadline_exhausted"] = True
                    return False
                # 巡检中途监控词可能被删（其下条目会级联消失）：诚实跳过其余候选，
                # 记 degraded——不让外键冲突伪装成"去重"（冒烟测试抓到的真实 race）。
                if persist and not self.store.watch_query_exists(query_id):
                    summary["counters"]["degraded"] += 1
                    summary["warnings"].append("监控词在巡检中途被删除，其余候选已跳过")
                    return False
                cand_progress = None
                if emit:
                    span = slot_size * 0.78 / max(1, candidate_total)
                    cbase = slot_base + slot_size * 0.22 + (cand_index - 1) * span
                    cand_progress = {
                        "emit": emit, "query": query,
                        "query_index": q_index, "query_total": q_total,
                        "candidate_index": cand_index,
                        "candidate_total": candidate_total,
                        "base": cbase, "end": cbase + span,
                    }
                self._process_candidate(query_id, cand, summary, persist, e_score,
                                        e_prev, growth, breadth, screen_e, state,
                                        domain, domain_source, cancel_check,
                                        markers=markers,
                                        progress_ctx=cand_progress)
        finally:
            # 新增数按本 query 实际进入 summary 的条目统计（含测试包装
            # _process_candidate 的场景）；跨轮已见 = 命中 − 新增。
            new_entries = max(0, len(summary["entries"]) - entries_before)
            query_info["new_entries"] = new_entries
            query_info["existing_url_hits"] = max(0, len(kept) - new_entries)
        if emit:
            emit("collecting",
                 f"第 {q_index}/{q_total} 个话题「{query}」采集与初筛完成：共 {candidate_total} 条候选",
                 slot_base + slot_size,
                 query=query, query_index=q_index, query_total=q_total)
        return False

    def _watch_query_row(self, query_id: int) -> Optional[Dict[str, Any]]:
        """读监控词整行（用户手设领域 + 推断缓存）。store 无该方法/读失败 → None
        （按"无领域信息"继续，领域链自然落到后续环节）。"""
        try:
            getter = getattr(self.store, "get_watch_query", None)
            if getter is None:
                return None
            row = getter(int(query_id))
            return dict(row) if isinstance(row, dict) else None
        except Exception:  # noqa: BLE001  读行失败不拖垮巡检
            return None

    def _resolve_domain(self, query: str, row: Optional[Dict[str, Any]],
                        summary: Dict[str, Any]) -> Tuple[str, str]:
        """监控词 → (领域, 来源)。领域模块不可用/解析失败 → ("", "none")，
        runner 降级为无领域模式继续巡检（不静默：失败留 warning）。"""
        d = self.domains
        if d is None:
            return "", "none"
        try:
            domain_rules = self.rules.get("domain") or {}
            out = d.resolve_domain(
                str((row or {}).get("domain") or ""), query, row or {}, self.store,
                None,
                now_iso=_now_iso(),
                ttl_days=float(domain_rules.get("infer_ttl_days", 30)),
                history_min=int(domain_rules.get("history_min", 2)))
            if not (isinstance(out, tuple) and len(out) == 2):
                return "", "none"
            return str(out[0] or ""), str(out[1] or "none")
        except Exception:  # noqa: BLE001  领域解析失败 → 无领域模式
            summary["warnings"].append("领域解析失败（analysis_degraded）")
            return "", "none"

    def _latest_e_baseline(self, query_id: int) -> Optional[Dict[str, Any]]:
        """取环比基准记录：优先 W5 latest_e_record_for_query（带 scan_id/
        created_at）；方法不存在时退回 latest_e_for_query（只有 e_score）。
        读失败/无历史 → None（按无基准处理，不猜）。"""
        getter = getattr(self.store, "latest_e_record_for_query", None)
        if callable(getter):
            try:
                rec = getter(int(query_id))
            except Exception:  # noqa: BLE001  基准读取失败只影响环比
                rec = None
            if isinstance(rec, dict):
                return rec
            if rec is None:
                # W5 方法明确回答"无基准"：以它为准，不再用旧方法兜。
                return None
        try:
            prev = self.store.latest_e_for_query(int(query_id))
        except Exception:  # noqa: BLE001  基准读取失败只影响环比
            return None
        if prev is None:
            return None
        return {"e_score": prev, "entry_id": None,
                "created_at": None, "scan_id": None}

    def _process_candidate(self, query_id: int, cand: FeedCandidate,
                           summary: Dict[str, Any], persist: bool,
                           e_score: Optional[float], e_prev: Optional[float],
                           growth: Optional[float], breadth: Dict[str, Any],
                           screen_e: float,
                           state: Dict[str, int], domain: str = "",
                           domain_source: str = "",
                           cancel_check: Optional[Callable[[], bool]] = None,
                           markers: Optional[Dict[str, Any]] = None,
                           progress_ctx: Optional[Dict[str, Any]] = None) -> bool:
        """处理单条候选：落库/跨轮去重 → 本地初扫 → 门槛 → 深查 → 风险 → 回填。

        返回 True 表示新条目（已计入 candidates/new_candidates）；False 表示
        URL 已在库（计入 deduped/existing_url_hits 并 touch 最近可见时间）。
        """
        pc = progress_ctx or {}
        emit = pc.get("emit")
        cbase = cend = cspan = 0.0
        if emit:
            cbase = float(pc.get("base") or 0.0)
            cend = float(pc.get("end") or cbase)
            cspan = max(0.0, cend - cbase)
            title = str(cand.title or "").strip()[:28] or "（无标题）"
            emit("collecting",
                 f"正在初筛第 {pc.get('query_index')}/{pc.get('query_total')} 个话题"
                 f"第 {pc.get('candidate_index')}/{pc.get('candidate_total')} 条候选：{title}",
                 cbase + cspan * 0.10,
                 query=pc.get("query"), query_index=pc.get("query_index"),
                 query_total=pc.get("query_total"),
                 candidate_index=pc.get("candidate_index"),
                 candidate_total=pc.get("candidate_total"))
        now = _now_iso()
        # 阶段一：本地初扫（零 LLM）——提前到 add 之前：marker_points 随首写
        # 落库，初扫结果复用给深查（共享 AnalysisState 缓存），排序阶段已预扫
        # 的 markers 直接透传，避免重复扫描。
        if markers is None:
            from mylocalai.rumor.patterns import scan_markers
            markers = scan_markers(f"{cand.title}\n{cand.snippet}")
        entry_id: Optional[int] = None
        if persist:
            topic_kwargs: Dict[str, Any] = {}
            if self._feed_topic_domain:
                topic_kwargs = {"topic_domain": domain,
                                "topic_domain_source": domain_source}
            # W5 新字段按 store 实际签名显式透传：新 store 自动带上；老签名
            # （或只有 **extra 的旧桩）不硬传，保持旧 store 的 extra 契约。
            extra_kwargs = _supported_kwargs(self.store.add_feed_entry, {
                "scan_id": summary.get("scan_id"),
                "published_at": cand.published_at,
                "first_seen_at": now, "last_seen_at": now, "seen_count": 1,
                "last_scan_id": summary.get("scan_id"),
                "marker_points": markers.get("marker_points", 0)})
            entry_id = self.store.add_feed_entry(
                query_id=query_id, title=cand.title, url=cand.url,
                snippet=cand.snippet, domain=cand.domain, domain_tier=cand.domain_tier,
                discovered_at=cand.published_at, e_score=e_score,
                **topic_kwargs, **extra_kwargs)
            if entry_id is None:
                summary["counters"]["deduped"] += 1     # URL 已在库：跨巡检去重
                summary["counters"]["existing_url_hits"] += 1
                touch = getattr(self.store, "touch_feed_entry", None)
                if callable(touch):
                    try:
                        touch(cand.url, seen_at=now, scan_id=summary.get("scan_id"))
                    except Exception:  # noqa: BLE001  触达记账失败不改变去重结果
                        pass
                return False
        summary["counters"]["candidates"] += 1
        summary["counters"]["new_candidates"] += 1

        hot = e_score is not None and e_score >= screen_e
        needs_deep = hot or bool(markers.get("risk_hits"))

        rumor: Optional[Dict[str, Any]] = None
        status = "screened"
        deep_status = "not_triggered"
        deep_reason = "below_threshold"
        # deep_trigger 独立于结果：记录"为什么进入深查"（marker_triggered /
        # heat_threshold_met）；未触发为空串。预算/截止耗尽时 deep_status/
        # deep_reason 照旧反映未执行原因，deep_trigger 仍说明门槛曾触发。
        deep_trigger = ""
        if needs_deep:
            deep_trigger = ("marker_triggered" if markers.get("risk_hits")
                            else "heat_threshold_met")
            # 深查会发起检索/LLM 外发：开跑前再核验一次实时授权（BUG-04）。
            if not self._external_authorized_now():
                raise _ExternalProcessingRevoked()
            if state["verify_left"] <= 0 and not state.get("unlimited_deep_verify"):
                deep_status = "budget_exhausted"
                deep_reason = "verification_budget_exhausted"
            elif _deadline_left() <= 0 and not state.get("unlimited_deep_verify"):
                deep_status = "deadline_exhausted"
                deep_reason = "deadline_exhausted"
            else:
                if emit:
                    title = str(cand.title or "").strip()[:28] or "（无标题）"
                    emit("verifying",
                         f"正在深查第 {pc.get('query_index')}/{pc.get('query_total')} 个话题"
                         f"第 {pc.get('candidate_index')}/{pc.get('candidate_total')} 条候选：{title}",
                         cbase + cspan * 0.35,
                         query=pc.get("query"), query_index=pc.get("query_index"),
                         query_total=pc.get("query_total"),
                         candidate_index=pc.get("candidate_index"),
                         candidate_total=pc.get("candidate_total"))
                status, rumor, deep_status, deep_reason = self._deep_verify(
                    cand, summary, state, domain, deep_trigger, markers,
                    cancel_check)
                if emit:
                    emit("verifying",
                         f"深查完成：第 {pc.get('query_index')}/{pc.get('query_total')} 个话题"
                         f"第 {pc.get('candidate_index')}/{pc.get('candidate_total')} 条候选"
                         f"（{deep_status}）",
                         cend,
                         query=pc.get("query"), query_index=pc.get("query_index"),
                         query_total=pc.get("query_total"),
                         candidate_index=pc.get("candidate_index"),
                         candidate_total=pc.get("candidate_total"))
            if deep_status in ("degraded", "deadline_exhausted"):
                _record_failure(summary, "verification", deep_reason or deep_status,
                                query_id=query_id)

        risk = assess_spread_risk(
            heat=e_score if e_score is not None else 0.0,
            # signed_change 无上界：E 较上轮翻倍以上时 (new-old)/old > 1，
            # 而 risk 只收 [-1,1]（超出会抛 ValueError）。传 risk 前夹取，
            # None（无基准）保持 None；queries[].growth 仍用未夹取的原始值展示。
            growth=_clamp_growth(growth), breadth=breadth,
            rumor=rumor, rules=self.rules)

        verdict = rumor or {}
        dossier_id = verdict.get("dossier_id")
        marker_points = markers.get("marker_points", 0)
        entry = {"query_id": query_id, "title": cand.title, "url": cand.url,
                 "snippet": cand.snippet or "",
                 "domain": cand.domain, "domain_tier": cand.domain_tier,
                 "source_tier": cand.domain_tier,
                 "topic_domain": domain, "topic_domain_source": domain_source,
                 "discovered_at": cand.published_at,
                 "published_at": cand.published_at,
                 "first_seen_at": now, "seen_count": 1, "is_new_this_scan": True,
                 "e_score": e_score,
                 "e_prev": e_prev, "risk_level": risk["level"],
                 "risk_reasons": risk["reasons"],
                 "spread_risk_score": risk["score"],
                 "spread_risk_factors": risk["factors"],
                 "status": status,
                 "deep_status": deep_status, "deep_reason": deep_reason,
                 "deep_trigger": deep_trigger,
                 "verdict_label": verdict.get("label", ""),
                 "verdict_confidence": verdict.get("confidence") or "",
                 "has_factual_claim": verdict.get("has_factual_claim"),
                 "verdict_basis": verdict.get("claim_basis") or "",
                 "risk_score": verdict.get("risk_score"),
                 "dossier_id": dossier_id,
                 "markers": marker_points,
                 "marker_hits": list((markers.get("risk_hits") or {}).keys())}
        if persist and entry_id is not None:
            self.store.update_feed_entry(
                entry_id, status=status, risk_level=risk["level"],
                risk_reasons=risk["reasons"],
                verdict_label=entry["verdict_label"],
                risk_score=entry["risk_score"], e_prev=e_prev,
                topic_domain=domain, topic_domain_source=domain_source,
                deep_status=deep_status, deep_reason=deep_reason,
                dossier_id=dossier_id, deep_trigger=deep_trigger,
                verdict_confidence=entry["verdict_confidence"],
                verdict_basis=entry["verdict_basis"],
                has_factual_claim=entry["has_factual_claim"],
                marker_points=marker_points)
            entry["id"] = entry_id
        summary["entries"].append(entry)
        return True

    def _deep_verify(self, cand: FeedCandidate, summary: Dict[str, Any],
                      state: Dict[str, int], domain: str = "",
                      trigger_reason: str = "completed",
                      marker_result: Optional[Dict[str, Any]] = None,
                      cancel_check: Optional[Callable[[], bool]] = None
                     ) -> Tuple[str, Optional[Dict[str, Any]], str, str]:
        """阶段二：RumorAgent 全链路 + 建档。失败降级不抛，不编 verdict。

        第四、五返回值是封闭的 deep_status/deep_reason 领域维度；不改变既有
        status 的语义。AnalysisState 与传给 analyze 的已规整、截断文本一致，
        使本地 marker 初扫结果可由 RumorAgent 的共享 state 复用。
        """
        from mylocalai.rumor.state import AnalysisState
        from mylocalai.util.text_safety import sanitize_text

        state["verify_left"] = max(0, state["verify_left"] - 1)   # 预算先扣后跑
        text = sanitize_text(f"{cand.title}\n{cand.snippet}").strip()[:AGENT_MAX_CHARS]
        hints = self._domain_hints(domain)
        t0 = time.perf_counter()
        try:
            agent = self._get_agent()
            analysis_state = self._verify_state(text, hints, agent, marker_result)
            import inspect
            try:
                supports_state = "state" in inspect.signature(agent.analyze).parameters
            except (TypeError, ValueError):
                supports_state = False
            if supports_state:
                result = _analyze_with_optional_unlimited_deadline(
                    agent, text, state=analysis_state,
                    unlimited=bool(state.get("unlimited_deep_verify")),
                    cancel_check=cancel_check)
            else:
                # 老桩/兼容 Agent 可能还没有 state 参数；真实 RumorAgent 支持共享状态。
                # 仍传 domain_hints，保持此前领域检索行为。
                result = _analyze_with_optional_unlimited_deadline(
                    agent, text, domain_hints=hints,
                    unlimited=bool(state.get("unlimited_deep_verify")),
                    cancel_check=cancel_check)
        except Exception as exc:  # noqa: BLE001  引擎异常 → 候选保留、状态如实
            summary["counters"]["degraded"] += 1
            # 报告会持久化 warnings；只暴露稳定原因码，不把异常文本、URL、密钥
            # 或可能包含提示词的模型错误串写入报告 payload。
            summary["warnings"].append("深查失败（analysis_exception）")
            _record_failure(summary, "verification", "analysis_exception")
            return "verify_failed", None, "failed", "analysis_exception"
        if not isinstance(result, dict) or not result.get("label"):
            summary["counters"]["degraded"] += 1
            _record_failure(summary, "verification", "agent_error")
            return "verify_failed", None, "failed", "agent_error"
        degraded = bool(result.get("degraded_components") or result.get("agent_error"))
        evidence = result.get("evidence_book")
        degraded = degraded or (isinstance(evidence, dict) and
                                 (bool(evidence.get("error")) or
                                  bool(evidence.get("llm_error"))))
        if degraded:
            summary["counters"]["degraded"] += 1

        dossier_id = None
        try:
            if self.privacy.result_allowed():
                dossier_id = self.dossiers.start_dossier(
                    text, title=cand.title[:24] or "平台巡检", input_kind="topic",
                    claim_excerpt=cand.title[:200])
                if dossier_id is not None:
                    self.dossiers.record_analysis(
                        dossier_id, result, kind="platform_verify",
                        duration_s=time.perf_counter() - t0)
                    heat_detail = _heat_detail_for_dossier(result)
                    if heat_detail:
                        self.dossiers.record_heat(dossier_id, heat_detail)
        except Exception:  # noqa: BLE001  建档失败不影响结论呈现
            summary["counters"]["degraded"] += 1
            # warnings 会进入巡检报告持久层，仅记录稳定码，不存异常串。
            summary["warnings"].append("建档失败（dossier_error）")
            dossier_id = None

        summary["counters"]["verified"] += 1
        if result.get("mode") == "timeout":
            deep_status, deep_reason = "deadline_exhausted", "deadline_exhausted"
        else:
            deep_status = "degraded" if degraded else "completed"
            deep_reason = "analysis_degraded" if degraded else trigger_reason
        # rumor 元数据随结果回传：risk 用它计 rumor 因素；_process_candidate 把
        # verdict 置信度/依据/是否有可核实陈述/建档 id 回写条目与表。
        has_claim = result.get("has_factual_claim")
        if not isinstance(has_claim, bool):
            has_claim = None
        raw_degraded = result.get("degraded_components")
        rumor = {"label": str(result.get("label") or ""),
                 "risk_score": result.get("risk_score"),
                 "confidence": str(result.get("confidence") or ""),
                 "has_factual_claim": has_claim,
                 "claim_basis": str(result.get("claim_basis") or ""),
                 "degraded_components": (list(raw_degraded)
                                         if isinstance(raw_degraded, (list, tuple, set))
                                         else []),
                 "dossier_id": dossier_id}
        return "verified", rumor, deep_status, deep_reason

    def _build_report(self, summary: Dict[str, Any], scan_id: Optional[int],
                      persist: bool,
                      cancel_check: Optional[Callable[[], bool]],
                      unlimited_deadline: bool = False) -> Optional[Dict[str, Any]]:
        """生成一轮巡检报告（platform.report.PatrolReport）并挂进 summary。

        位置：scan() 里 status 定稿后、_finish 前——报告要读到定稿的
        scan_status 与全部计数；skipped 与"无监控词"两条早退路径没有可汇总的
        一轮，直接 return 不走到这里。

        入参（skills 契约）：entries/queries/counters/warnings 取自 summary，
        prev_scan 是上一轮 scan_runs 行（环比基准），cancel_check 透传
        （已取消的巡检 → 报告记 llm_status=cancelled，不白烧一次 LLM）。

        降级文化（每个出口都有降级，scan 主流程绝不因本阶段抛异常）：
          - 报告技能未注入且 import 失败 → 只留 warning，不产报告；
          - prev_scan 取不到（store 无该方法/读失败/首轮）→ None，报告按
            "无基准"处理（changes={}，不假装有环比）；
          - build 自身承诺永不抛，这里仍兜最外层异常：任何意外只落成
            warning「巡检报告生成失败：...」并返回 None；
          - 落库失败（save_report 抛：如 llm_status 越界/外键冲突）同样只留
            warning「巡检报告落库失败：...」——报告已进 summary 照常呈现。
        """
        try:
            report_skill = self._get_report()
            if report_skill is None:
                summary["warnings"].append(
                    "巡检报告未生成：报告技能不可用（模块缺失或装配失败）")
                return None
            prev_scan: Optional[Dict[str, Any]] = None
            if scan_id is not None:
                try:
                    prev_scan = self.store.previous_scan_run(scan_id)
                except Exception:  # noqa: BLE001  基准轮缺失只影响环比
                    summary["warnings"].append("上一轮巡检读取失败，报告不含环比")
            # 报告 LLM 调用有独立预算面（rules["report"]["deadline_s"]，默认
            # 3600s（1 小时）；<=0 不限）——与深查的 deadline scope 同一机制、互不占用。
            if unlimited_deadline:
                scope_s = 0.0
            else:
                try:
                    scope_s = float((self.rules.get("report") or {}).get("deadline_s", 3600) or 0)
                except (TypeError, ValueError):
                    scope_s = 0.0
            from mylocalai.llm import llm_cache
            build_kwargs: Dict[str, Any] = dict(
                scan_id=scan_id,
                scan_status=summary["status"],
                entries=summary.get("entries") or [],
                queries=summary.get("queries") or [],
                counters=summary.get("counters") or {},
                warnings=summary.get("warnings") or [],
                prev_scan=prev_scan,
                cancel_check=cancel_check)
            # W2 build 新增 failures（阶段错误码聚合）；W2 未落盘/旧桩的
            # build 不接受该参数时退回旧调用，报告阶段兼容过渡。
            if _accepts_kwarg(report_skill.build, "failures"):
                build_kwargs["failures"] = summary.get("failures") or []
            with llm_cache.deadline_scope(scope_s if scope_s > 0 else None):
                report = report_skill.build(**build_kwargs)
        except Exception:  # noqa: BLE001  报告是增益面：绝不炸 scan
            summary["warnings"].append("巡检报告生成失败（report_error）")
            return None
        if not isinstance(report, dict):
            summary["warnings"].append("巡检报告生成失败：返回形状不是对象")
            return None
        summary["report"] = report
        if persist and scan_id is not None and hasattr(self.store, "save_report"):
            try:
                self.store.save_report(
                    scan_id, title=report.get("title", ""),
                    llm_status=report.get("llm_status", ""),
                    status=report.get("scan_status", ""), payload=report)
            except Exception:  # noqa: BLE001  落库失败不影响报告呈现
                summary["warnings"].append("巡检报告落库失败（report_persist_error）")
        return report

    def _finish(self, scan_id: Optional[int], summary: Dict[str, Any],
                started: float) -> None:
        """收尾：scan_runs 落账 + 耗时。记账失败只留 warning，不影响返回。"""
        if scan_id is None:
            return
        try:
            self.store.finish_scan_run(
                scan_id, summary["status"],
                queries=summary["counters"]["queries"],
                candidates=summary["counters"]["candidates"],
                verified=summary["counters"]["verified"],
                degraded=summary["counters"]["degraded"],
                error=summary["error"])
        except Exception:  # noqa: BLE001
            summary["warnings"].append("scan_runs 收尾失败（store_error）")


# ---- 模块级纯助手 ----


def _now_iso() -> str:
    """本地时间戳（ISO 秒级、带偏移；与 store._now 同时格式）。
    供领域解析 now_iso 用：T2 的 TTL 比较吃 fromisoformat，带偏移本地/UTC 皆可。"""
    from datetime import datetime
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _stable_error_code(error: Any, default: str) -> str:
    """从 provider 错误提取稳定码；不把 URL、异常文本等写入报告。"""
    import re
    match = re.match(r"\s*([A-Za-z][A-Za-z0-9_]{0,63})", str(error or ""))
    return match.group(1) if match else default


def _nonnegative_float(value: Any, default: float) -> float:
    """规则数值读取器：坏值或负值回退，0 明确代表不限。"""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return float(default)
    return out if out >= 0 else float(default)


def _finite_number(value: Any) -> Optional[float]:
    """有限实数转换；None/bool/非数值/NaN/Inf → None（不把坏值当 0）。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    import math
    return out if math.isfinite(out) else None


def _clamp_growth(growth: Optional[float]) -> Optional[float]:
    """传给 risk 的 growth：None 保持 None；有符号小数夹取到 [-1, 1]。

    signed_change 的数学值可超出 [-1,1]（如 E 30→80 得 1.6667），risk 的
    输入校验只接受 [-1,1]；夹取只影响 risk 的增速因素/文案，不影响
    queries[].growth 的原始有符号百分比（展示用）。非有限/非法值退 None。
    """
    value = _finite_number(growth)
    if value is None:
        return None
    return max(-1.0, min(1.0, value))


def _signature_params(func: Any) -> Dict[str, Any]:
    """取可调用对象的签名参数表；内建/不可检查对象返回空表（保守）。"""
    try:
        import inspect
        return dict(inspect.signature(func).parameters)
    except (AttributeError, TypeError, ValueError):
        return {}


def _accepts_kwarg(func: Any, name: str) -> bool:
    """func 是否显式接受 name（或带 **kwargs）——可选参数透传用。"""
    import inspect
    params = _signature_params(func)
    if name in params:
        return True
    return any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _supported_kwargs(func: Any, extras: Dict[str, Any]) -> Dict[str, Any]:
    """只保留 func 签名里**显式声明**的字段：W5 新字段落盘后自动透传；
    只有 **extra 的老签名/旧桩不会被新字段污染（旧行为契约不变）。"""
    params = _signature_params(func)
    return {key: value for key, value in extras.items() if key in params}


def _deadline_expired(state: Dict[str, Any]) -> bool:
    """巡查级绝对截止检查；缺失 deadline 表示 unlimited。"""
    deadline_at = state.get("deadline_at")
    if deadline_at is None:
        return False
    return time.monotonic() >= float(deadline_at)


def _record_failure(summary: Dict[str, Any], stage: str, code: str,
                    *, query_id: Optional[int] = None,
                    provider: Optional[str] = None) -> None:
    """记入稳定、可聚合的阶段错误码，同时兼容既有中文 warning 展示。"""
    failure: Dict[str, Any] = {"stage": str(stage), "code": _stable_error_code(code, "unknown_error")}
    if query_id is not None:
        failure["query_id"] = int(query_id)
    if provider:
        # provider 是内部源标识，不接受自由错误串；限制长度避免异常配置污染摘要。
        failure["provider"] = str(provider)[:64]
    summary.setdefault("failures", []).append(failure)
    summary.setdefault("warnings", []).append(
        f"巡查阶段降级（{failure['stage']}:{failure['code']}）")


def _feed_store_supports_topic_domain(store: Any) -> bool:
    """store.add_feed_entry 是否已收 topic_domain 参数（数据层 v7 落地检测）。
    未落地时不传该字段、巡检其余流程不变；落地后自动带上（并行集成过渡用）。"""
    try:
        import inspect
        params = inspect.signature(store.add_feed_entry).parameters
    except (AttributeError, TypeError, ValueError):
        return False
    return "topic_domain" in params


def _lazy(module_path: str, attr: str) -> Callable[..., Any]:
    """延迟 import 的组件函数（装配时才拉 classic，平台包顶层不 import 引擎）。"""
    def _call(*args: Any, **kwargs: Any) -> Any:
        import importlib
        mod = importlib.import_module(module_path)
        return getattr(mod, attr)(*args, **kwargs)
    return _call


def _analyze_with_optional_unlimited_deadline(agent: Any, text: str,
                                              *, unlimited: bool,
                                              **kwargs: Any) -> Any:
    """Apply per-call unlimited wait only to RumorAgent; keep legacy stubs intact."""
    from mylocalai.rumor.agent import RumorAgent
    if unlimited:
        if isinstance(agent, RumorAgent):
            kwargs["deadline_override"] = None
    if not isinstance(agent, RumorAgent):
        kwargs.pop("cancel_check", None)
    return agent.analyze(text, **kwargs)


def _cancelled(cancel_check: Optional[Callable[[], bool]]) -> bool:
    try:
        return bool(cancel_check()) if cancel_check is not None else False
    except Exception:  # noqa: BLE001  探测失败不误杀巡检
        return False


def _deadline_left() -> float:
    """深查总预算剩余秒数（llm_cache 单调钟口径）。未设预算返回 inf（不限）；
    预算面不可用返回 0（保守：不开新深查）。"""
    try:
        from mylocalai.llm import llm_cache
        left = llm_cache.remaining_seconds()
        return float("inf") if left is None else max(0.0, float(left))
    except Exception:  # noqa: BLE001  预算面不可用 → 保守不开新深查
        return 0.0


def _breadth_stats(cands: List[FeedCandidate]) -> Dict[str, Any]:
    """覆盖面统计：条目数 + 去重域名数 + 各档计数 + 官方/权威媒体档计数。

    - distinct_hosts：从 URL 取 hostname 小写去重，解析失败退回 cand.domain；
      W4 risk 的 breadth 因素按 distinct_hosts（缺失才退回 total）计分。
    - tier_counts：按 domain_tier 原样计数（展示用，不参与分数）。
    - official=OFFICIAL_TIERS 计数；reliable=official+TIER_MEDIA 计数（仅展示）。
    """
    from urllib.parse import urlparse

    from mylocalai.retrieval.sources import OFFICIAL_TIERS, TIER_MEDIA
    official = sum(1 for c in cands if c.domain_tier in OFFICIAL_TIERS)
    media = sum(1 for c in cands if c.domain_tier == TIER_MEDIA)
    hosts = set()
    tier_counts: Dict[str, int] = {}
    for cand in cands:
        host = ""
        try:
            host = (urlparse(str(cand.url or "")).hostname or "").lower()
        except Exception:  # noqa: BLE001  URL 解析失败退回 domain
            host = ""
        if not host:
            host = str(cand.domain or "").lower()
        if host:
            hosts.add(host)
        tier = str(cand.domain_tier or "")
        tier_counts[tier] = tier_counts.get(tier, 0) + 1
    return {"total": len(cands), "official": official,
            "reliable": official + media,
            "distinct_hosts": len(hosts), "tier_counts": tier_counts}


def _heat_detail_for_dossier(result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """从 agent 结果里取热度细节（detail 形状含 x/y/z/score）；没有返回 None。"""
    detail = result.get("attention_detail") or result.get("heat_detail")
    return detail if isinstance(detail, dict) and "score" in detail else None
