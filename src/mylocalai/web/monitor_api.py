# -*- coding: utf-8 -*-
"""领域监测订阅 API（专业用户 B · 阶段 3）：CRUD + 立即运行 + 调度线程。

端点（本地、无鉴权，与既有 API 一致）：
  GET    /api/subscriptions              列表（当前档案工作区）
  POST   /api/subscriptions              新建 {topic, keywords, domains, frequency_s}
  PUT    /api/subscriptions/{id}         改主题/关键词/域名/频率/启停
  DELETE /api/subscriptions/{id}         删除
  POST   /api/subscriptions/{id}/run-now   立即跑一轮（202 + 后台线程）
  GET    /api/subscriptions/{id}         详情 + 运行历史 + 最新变化卡
  GET    /api/subscriptions/{id}/runs    运行历史

调度：web 应用 lifespan 起一个 daemon 线程（tick 60s，串行，单 worker 假设），
到期的订阅逐轮跑检；多 worker 部署时只有主进程调度（启动时告警，与
app._warn_if_multiworker 同口径）。频率下限 300s（防把搜索引擎打爆）。

角色闸（v6 角色权限层）：写/运行端点（POST/PUT/DELETE 订阅与 run-now）要求
当前激活档案的 role ∈ {monitor, full}——领域监测是"专业用户·领域监测"工作区
的面板能力；其余角色 403（诚实中文 detail）。读端点（GET）不做角色闸，只按
profile_id 归属分家。

分家：订阅归当前激活档案工作区；跨工作区访问 → 404（不泄露存在性）。
授权：每轮运行前查 public-search 外发授权，未过 → blocked + 订阅暂停，零外发。
"""

from __future__ import annotations

import threading
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from mylocalai.assistant import tools_monitor
from mylocalai.dossier.subscriptions import (MAX_DOMAINS, MAX_KEYWORDS, MAX_TOPIC,
                                             MIN_FREQUENCY_S, SubscriptionStore)

router = APIRouter()

_store: Optional[SubscriptionStore] = None
_dossiers_factory: Optional[Any] = None       # 测试注入点：返回带 store/DossierService
_running: set = set()                          # 正在跑的 subscription_id（防重入）
_running_lock = threading.Lock()

#: 调度线程 tick 间隔（秒）；先睡再扫，短生命进程（测试）不会触发首轮
TICK_S = 60.0
#: 每 tick 最多跑的订阅数（串行，防一轮拖死整个 tick）
DUE_LIMIT = 3


def get_subscription_store() -> SubscriptionStore:
    """订阅存储单例（测试注入点）。"""
    global _store
    if _store is None:
        _store = SubscriptionStore()
    return _store


def _dossiers() -> Any:
    if _dossiers_factory is not None:
        return _dossiers_factory()
    from mylocalai.dossier.service import DossierService
    return DossierService()


def _active_profile_id() -> Optional[int]:
    """当前激活档案工作区 id（与 subscriptions 同库）。

    N1（计划 0.7 / 契约 §2、§6）：解析失败 → 503，绝不退化成"不过滤=全库读取"；
    健康库确实没有激活档案时仍返回 None（照旧不过滤）。
    """
    try:
        from mylocalai.dossier.profiles import resolve_active_profile_id
        return resolve_active_profile_id(get_subscription_store())
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001  档案库不可用 → fail-closed
        import logging
        logging.getLogger("mylocalai.web").warning(
            "订阅接口激活档案解析失败，已拒绝本次请求（fail-closed）: %s: %s",
            type(exc).__name__, exc)
        raise HTTPException(
            status_code=503,
            detail=("当前档案工作区状态不可读（档案库可能损坏/被占用），"
                    "无法确定订阅归属，已拒绝本次请求以避免跨工作区读取；"
                    f"请检查档案库后重试：{type(exc).__name__}: {exc}"))


#: 领域监测面板的角色闸（语义基线）：写/运行端点仅 monitor（专业用户·领域监测）
#: 与 full。layperson/analyst 403。
_MONITOR_PANEL_ROLES = ("monitor", "full")


def _active_role() -> str:
    """当前激活档案工作区的角色（沿 web 层 profiles store 单例读，同一数据源）。

    N2（计划 0.7 / 契约 §2、§6）：角色解析失败/未知 → 503（fail-closed），
    受限写操作不得因故障默认 full。
    """
    try:
        from mylocalai.web.profiles_api import get_profile_store
        return get_profile_store().require_role_of(_active_profile_id())
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001  角色读失败/未知 → 受限操作拒绝
        raise HTTPException(
            status_code=503,
            detail=("当前档案工作区的角色读取失败，已拒绝本次受限操作"
                    f"（不再默认按 full 放行）：{type(exc).__name__}: {exc}"))


def _require_panel_role(roles: tuple, message: str) -> None:
    """面板服务端角色闸：当前激活档案的角色不在 roles → 403（诚实中文 detail）。

    只用于写/运行端点；读端点按 profile_id 归属分家，不做角色闸。
    """
    if _active_role() not in roles:
        raise HTTPException(status_code=403, detail=message)


# ---------------------------------------------------------------------------
# 协作取消（计划 0.6 / 契约 §8）
# ---------------------------------------------------------------------------
#: 运行中订阅的取消令牌（sub_id → Event）。暂停/删除/撤权时置位，worker 的
#: cancel_check 读到后不再写证据、也不把用户暂停的订阅恢复为 enabled。
_run_tokens: Dict[int, threading.Event] = {}


def _register_run(sub_id: int) -> Optional[threading.Event]:
    """原子登记一轮运行：占位 + 取消令牌；已在跑（返回 None）。

    占位与令牌在同一把锁里创建，避免"刚起跑就被暂停"时取消信号丢失。
    """
    with _running_lock:
        if int(sub_id) in _running:
            return None
        _running.add(int(sub_id))
        token = _run_tokens.get(int(sub_id))
        if token is None:
            token = threading.Event()
            _run_tokens[int(sub_id)] = token
        return token


def _finish_run(sub_id: int, token: threading.Event) -> None:
    """收尾一轮运行：摘令牌 + 释放占位（幂等）。"""
    with _running_lock:
        if _run_tokens.get(int(sub_id)) is token:
            _run_tokens.pop(int(sub_id), None)
        _running.discard(int(sub_id))


def _cancel_run(sub_id: int) -> None:
    """向运行中的 worker 发协作取消信号（暂停/删除/撤权共用；幂等）。"""
    with _running_lock:
        token = _run_tokens.get(int(sub_id))
    if token is not None:
        token.set()


def _external_revoked() -> bool:
    """外发授权是否已被撤销（读不到偏好也按撤销处理，fail-closed）。"""
    try:
        from mylocalai.core.privacy import load_preferences
        return not load_preferences().external_allowed("public-search")
    except Exception:  # noqa: BLE001  偏好不可读 → 按撤权处理（保守）
        return True


class _RunCancelled(RuntimeError):
    """订阅本轮已被协作取消（不再写证据 / 不再恢复订阅状态）。"""


class _CancellableDossiers:
    """worker 视角的 dossiers 门面：协作取消后拒绝证据写入。

    tools_monitor.run_subscription 的落库每一步都是 best-effort（try/except pass），
    所以用异常把"已取消"翻译成"不落盘"：取消后 start_dossier / record_heat 与底层
    store.add_evidence / store.evidence 直接抛，取消轮不再产生任何新证据
    （计划 0.6：旧 worker 完成后不再写证据）。
    """
    _WRITE_METHODS = ("start_dossier", "record_analysis", "record_heat",
                      "record_opinions", "record_deep_read")

    def __init__(self, inner: Any, cancel_check: Callable[[], bool]) -> None:
        self._inner = inner
        self._cancel_check = cancel_check

    def __getattr__(self, name: str) -> Any:
        if name in self._WRITE_METHODS and self._cancel_check():
            raise _RunCancelled("订阅本轮已取消：跳过证据写入")
        return getattr(self._inner, name)

    @property
    def store(self) -> Any:
        return _CancellableDossierStore(self._inner.store, self._cancel_check)


class _CancellableDossierStore:
    """DossierStore 的取消感知代理：取消后不写证据（也不读旧证据算批次号）。"""

    def __init__(self, inner: Any, cancel_check: Callable[[], bool]) -> None:
        self._inner = inner
        self._cancel_check = cancel_check

    def __getattr__(self, name: str) -> Any:
        if name in ("add_evidence", "evidence") and self._cancel_check():
            raise _RunCancelled("订阅本轮已取消：跳过证据读写")
        return getattr(self._inner, name)


class _WorkerSubscriptionStore:
    """worker 视角的订阅 store：旧快照不得把用户暂停的订阅恢复为 enabled。

    tools_monitor 的 _advance 用**起跑时的 sub 快照**判断 enabled；若本轮运行中
    用户点了暂停（enabled=0），旧快照仍带 enabled=1，会把订阅错误地恢复。
    这里在读库现状后剥掉 enabled=1/paused_reason 的写入（enabled=0 的暂停/终止
    路径保留原样）；其余读写全部委托给真 store。
    """

    def __init__(self, inner: Any, cancel_check: Callable[[], bool]) -> None:
        self._inner = inner
        self._cancel_check = cancel_check

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def update_subscription(self, sub_id: int, **fields: Any) -> Dict[str, Any]:
        if fields.get("enabled"):
            try:
                current = self._inner.get_subscription(int(sub_id)) or {}
            except Exception:  # noqa: BLE001  现状读不到就不写入 enabled（保守）
                current = {}
            if not current.get("enabled"):
                # 用户本轮已暂停：旧快照不得恢复启用/清暂停原因（陈旧快照竞态）
                fields.pop("enabled", None)
                fields.pop("paused_reason", None)
        if not fields:
            row = self._inner.get_subscription(int(sub_id))
            if row is None:
                raise ValueError(f"订阅不存在: {sub_id}")
            return row
        return self._inner.update_subscription(int(sub_id), **fields)


class SubscriptionIn(BaseModel):
    """POST /api/subscriptions 请求体。"""
    topic: str
    keywords: list = []
    domains: list = []
    frequency_s: int = 3600


class SubscriptionUpdate(BaseModel):
    """PUT /api/subscriptions/{id} 请求体（字段均可选）。"""
    topic: Optional[str] = None
    keywords: Optional[list] = None
    domains: Optional[list] = None
    frequency_s: Optional[int] = None
    enabled: Optional[bool] = None


def _validate(topic: str, keywords: list, domains: list, frequency_s: int) -> None:
    topic = str(topic or "").strip()
    if not topic:
        raise HTTPException(status_code=400, detail="监测主题不能为空")
    if len(topic) > MAX_TOPIC:
        raise HTTPException(status_code=400, detail=f"监测主题过长（最多 {MAX_TOPIC} 字）")
    if len(keywords or []) > MAX_KEYWORDS:
        raise HTTPException(status_code=400,
                            detail=f"关键词过多（最多 {MAX_KEYWORDS} 个）")
    if len(domains or []) > MAX_DOMAINS:
        raise HTTPException(status_code=400,
                            detail=f"域名过多（每轮最多 {MAX_DOMAINS} 个 site: 限定）")
    if int(frequency_s) < MIN_FREQUENCY_S:
        raise HTTPException(status_code=400,
                            detail=f"频率过低（最少 {MIN_FREQUENCY_S} 秒，保护搜索引擎）")


def _sub_or_404(sub_id: int) -> Dict[str, Any]:
    store = get_subscription_store()
    sub = store.get_subscription(int(sub_id))
    if sub is None:
        raise HTTPException(status_code=404, detail=f"订阅不存在: {sub_id}")
    profile_id = _active_profile_id()
    owner = sub.get("profile_id")
    if profile_id is not None and owner is not None and int(owner) != int(profile_id):
        raise HTTPException(status_code=404, detail=f"订阅不存在: {sub_id}")
    return sub


@router.get("/api/subscriptions")
def subscriptions_list() -> Dict[str, Any]:
    """订阅列表（当前档案工作区）。"""
    store = get_subscription_store()
    profile_id = _active_profile_id()
    return {"subscriptions": store.list_subscriptions(profile_id=profile_id),
            "active_profile_id": profile_id,
            "min_frequency_s": MIN_FREQUENCY_S, "max_domains": MAX_DOMAINS}


@router.post("/api/subscriptions")
def subscriptions_create(req: SubscriptionIn) -> Dict[str, Any]:
    """新建订阅（角色不符 → 403；频率下限/域名上限 → 400）。"""
    _require_panel_role(
        _MONITOR_PANEL_ROLES,
        "领域监测面板仅对专业用户·领域监测工作区开放（当前工作区角色无此权限），"
        "请切换档案工作区后再试")
    _validate(req.topic, req.keywords, req.domains, req.frequency_s)
    store = get_subscription_store()
    try:
        sub_id = store.create_subscription(req.topic, req.keywords, req.domains,
                                           int(req.frequency_s),
                                           profile_id=_active_profile_id())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"subscription": store.get_subscription(sub_id)}


@router.put("/api/subscriptions/{sub_id}")
def subscriptions_update(sub_id: int, req: SubscriptionUpdate) -> Dict[str, Any]:
    """改主题/关键词/域名/频率/启停（角色不符 → 403；跨工作区 404）。"""
    _require_panel_role(
        _MONITOR_PANEL_ROLES,
        "领域监测面板仅对专业用户·领域监测工作区开放（当前工作区角色无此权限），"
        "请切换档案工作区后再试")
    _sub_or_404(int(sub_id))
    fields: Dict[str, Any] = {}
    if req.topic is not None:
        fields["topic"] = str(req.topic).strip()
    if req.keywords is not None:
        fields["keywords"] = [str(k).strip() for k in req.keywords if str(k).strip()]
    if req.domains is not None:
        fields["domains"] = [str(d).strip().lower() for d in req.domains if str(d).strip()]
    if req.frequency_s is not None:
        fields["frequency_s"] = int(req.frequency_s)
    if req.enabled is not None:
        fields["enabled"] = bool(req.enabled)
    if not fields:
        raise HTTPException(status_code=400, detail="没有要更新的字段")
    if "topic" in fields or "keywords" in fields or "domains" in fields \
            or "frequency_s" in fields:
        current = get_subscription_store().get_subscription(int(sub_id)) or {}
        topic = fields.get("topic", current.get("topic") or "")
        keywords = fields.get("keywords", current.get("keywords") or [])
        domains = fields.get("domains", current.get("domains") or [])
        frequency = fields.get("frequency_s", current.get("frequency_s") or 3600)
        _validate(topic, keywords, domains, frequency)
    try:
        row = get_subscription_store().update_subscription(int(sub_id), **fields)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "enabled" in fields and not fields["enabled"]:
        # 暂停 = 对运行中 worker 的协作取消信号：旧一轮不再写证据/恢复启用
        # （计划 0.6 / 契约 §8）。
        _cancel_run(int(sub_id))
    return {"subscription": row}


@router.delete("/api/subscriptions/{sub_id}")
def subscriptions_delete(sub_id: int) -> Dict[str, Any]:
    """删除订阅（角色不符 → 403；跨工作区 404）；运行中先发协作取消信号。"""
    _require_panel_role(
        _MONITOR_PANEL_ROLES,
        "领域监测面板仅对专业用户·领域监测工作区开放（当前工作区角色无此权限），"
        "请切换档案工作区后再试")
    _sub_or_404(int(sub_id))
    _cancel_run(int(sub_id))
    get_subscription_store().delete_subscription(int(sub_id))
    return {"deleted": True, "id": int(sub_id)}


@router.post("/api/subscriptions/{sub_id}/run-now", status_code=202)
def subscriptions_run_now(sub_id: int) -> Dict[str, Any]:
    """立即跑一轮（角色不符 → 403；202 + 后台线程；已在跑 → 409）。

    paused / 已取消（enabled=false，含授权闸自动暂停）→ 409 且**零外发**；
    两个 409 都发生在起线程之前（计划 0.6 / 契约 §8）。
    """
    _require_panel_role(
        _MONITOR_PANEL_ROLES,
        "领域监测面板仅对专业用户·领域监测工作区开放（当前工作区角色无此权限），"
        "请切换档案工作区后再试")
    sub = _sub_or_404(int(sub_id))
    if not sub.get("enabled"):
        raise HTTPException(
            status_code=409,
            detail="订阅已暂停或已取消，不会运行（本轮零外发）；"
                   "请先在面板恢复启用后再试")
    token = _register_run(int(sub_id))
    if token is None:
        raise HTTPException(status_code=409, detail="该订阅正在运行中，请稍候")
    # P2-10：started_at 用**本次 run-now 触发时刻**（请求到达即取），不取订阅创建
    # 时间、也不等后台线程真正开跑的建行时刻。
    triggered_at = tools_monitor.now_iso()
    try:
        threading.Thread(target=_run_worker, args=(int(sub_id), sub, token, triggered_at),
                         name=f"monitor-{int(sub_id)}", daemon=True).start()
    except BaseException:
        _finish_run(int(sub_id), token)
        raise
    return {"started": True, "id": int(sub_id)}


def _execute_run(sub_id: int, sub: Dict[str, Any], token: threading.Event,
                 started_at: Optional[str] = None) -> None:
    """跑一轮（run-now 线程与调度线程共用）：注入协作取消与证据写入闸。

    started_at（P2-10）：本轮实际触发时刻（run-now 请求到达 / 调度 tick 开始），
    透传给 run_subscription 写 subscription_runs.started_at；None 时退回建行时刻。

    - 取消/撤权后不再写证据（_CancellableDossiers）；
    - 旧快照不得把用户暂停的订阅恢复为 enabled（_WorkerSubscriptionStore）；
    - 无论成败都摘令牌、释放运行占位。
    """
    def _cancelled() -> bool:
        return bool(token.is_set()) or _external_revoked()

    try:
        store = _WorkerSubscriptionStore(get_subscription_store(), _cancelled)
        dossiers = _CancellableDossiers(_dossiers(), _cancelled)
        tools_monitor.run_subscription(store, sub, dossiers,
                                       cancel_check=_cancelled,
                                       started_at=started_at)
    except Exception:  # noqa: BLE001  run_subscription 永不抛，这里是双保险
        try:
            inner = get_subscription_store()
            inner.finish_run(inner.start_run(int(sub_id)), "error",
                             error="worker_exception")
        except Exception:  # noqa: BLE001
            pass
    finally:
        _finish_run(int(sub_id), token)


def _run_worker(sub_id: int, sub: Dict[str, Any],
                token: Optional[threading.Event] = None,
                started_at: Optional[str] = None) -> None:
    """后台线程入口（run-now 用）；令牌缺省时自建（兼容直接调用）。

    started_at：run-now 请求到达时刻（P2-10），写进本轮 started_at。
    """
    if token is None:
        token = _register_run(int(sub_id))
    if token is None:
        return
    _execute_run(int(sub_id), sub, token, started_at=started_at)


@router.get("/api/subscriptions/{sub_id}")
def subscriptions_detail(sub_id: int) -> Dict[str, Any]:
    """详情 + 运行历史 + 最新一轮的变化卡。"""
    sub = _sub_or_404(int(sub_id))
    store = get_subscription_store()
    runs = store.runs(int(sub_id), limit=20)
    card: Dict[str, Any] = {}
    latest = next((r for r in runs if str(r.get("status")) != "running"), None)
    if latest is not None:
        card = tools_monitor.change_card(sub, latest)
    return {"subscription": sub, "runs": runs, "card": card}


@router.get("/api/subscriptions/{sub_id}/runs")
def subscriptions_runs(sub_id: int) -> Dict[str, Any]:
    """运行历史（最新在前）。"""
    _sub_or_404(int(sub_id))
    return {"runs": get_subscription_store().runs(int(sub_id), limit=50)}


# ---------------------------------------------------------------------------
# 调度线程（web lifespan 驱动）
# ---------------------------------------------------------------------------

_scheduler_stop = threading.Event()


def scheduler_tick(now: Optional[str] = None) -> int:
    """跑一轮到期的订阅；返回实际开跑数（测试可直接调用）。

    与 run-now 共用同一套协作取消/证据闸；单订阅失败不影响其他订阅与 tick。
    """
    from datetime import datetime
    stamp = now or datetime.now().astimezone().isoformat(timespec="seconds")
    store = get_subscription_store()
    due = store.due_subscriptions(stamp, limit=DUE_LIMIT)
    started = 0
    for sub in due:
        sub_id = int(sub.get("id", 0))
        token = _register_run(sub_id)
        if token is None:            # 已在跑（手动 run-now 或上一 tick 未收尾）
            continue
        started += 1
        try:
            # P2-10：调度路径的 started_at = 本轮 tick 开始时刻（stamp），
            # 不用建行时刻/订阅创建时刻。
            _execute_run(sub_id, sub, token, started_at=stamp)
        except Exception:  # noqa: BLE001  单订阅失败不影响其他订阅与 tick
            _finish_run(sub_id, token)
    return started


def start_scheduler() -> threading.Thread:
    """起调度 daemon 线程（幂等保护由调用方——lifespan 只起一次）。"""
    _scheduler_stop.clear()

    def _loop() -> None:
        while not _scheduler_stop.wait(TICK_S):
            try:
                scheduler_tick()
            except Exception:  # noqa: BLE001  调度循环永不退出
                pass

    thread = threading.Thread(target=_loop, name="monitor-scheduler", daemon=True)
    thread.start()
    return thread


def stop_scheduler() -> None:
    _scheduler_stop.set()
