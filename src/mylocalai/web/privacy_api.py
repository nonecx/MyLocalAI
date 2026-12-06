# -*- coding: utf-8 -*-
"""User-managed local persistence and external-processing preferences.

口径（修复实施契约第 3 节）：
  - GET/PUT /api/privacy/preferences：读写偏好。**PUT 只改后续写入策略，永不删
    历史数据**（历史回收走下面的显式清理入口）。
  - GET /api/privacy/cleanup/preview：按类别预览"已到期、将被清理"的逐表计数
    （dry_run，只读）。
  - POST /api/privacy/cleanup：执行清理（categories=null 表示全部类别；dry_run=true
    等价于预览）。只清已到期行、幂等（第二次全 0）、不物理删除数据库/WAL；旧库
    缺表/缺列进入 skipped 而不是 500。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from mylocalai.core.privacy import (
    PrivacyPreferences,
    invalidate_preferences_cache,
    load_preferences,
    save_preferences,
)
from mylocalai.llm import llm_client

router = APIRouter(prefix="/api/privacy", tags=["privacy"])

#: 清理入口的 DossierStore 单例（测试注入点：patch 本模块 get_cleanup_store）。
_cleanup_store: Optional[Any] = None


def get_cleanup_store() -> Any:
    """清理/预览共用的档案库门面（与档案域同库；惰性构造，测试可替换）。"""
    global _cleanup_store
    if _cleanup_store is None:
        from mylocalai.dossier.store import DossierStore
        _cleanup_store = DossierStore()
    return _cleanup_store


class PreferencesIn(BaseModel):
    save_enabled: Dict[str, bool]
    retention_days: Dict[str, int]
    external_processing_enabled: bool = False
    external_processing_providers: List[str] = Field(default_factory=list)


class CleanupIn(BaseModel):
    """POST /api/privacy/cleanup 请求体。"""
    categories: Optional[List[str]] = None
    dry_run: bool = False


def _view(prefs: PrivacyPreferences) -> Dict[str, Any]:
    return prefs.as_dict() | {"warning": prefs.warning}


@router.get("/preferences")
def get_preferences() -> Dict[str, Any]:
    return _view(load_preferences())


@router.put("/preferences")
def put_preferences(body: PreferencesIn) -> Dict[str, Any]:
    try:
        prefs = save_preferences({
            "schema_version": 1,
            "save_enabled": body.save_enabled,
            "retention_days": body.retention_days,
            "external_processing_enabled": body.external_processing_enabled,
            "external_processing_providers": body.external_processing_providers,
        })
    except (TypeError, ValueError, OSError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # 双保险：save_preferences 已让新鲜度缓存失效；这里再显式失效一次，保证
    # 同一进程里的长生命周期 store（SessionStore/DossierService/BatchStore）
    # 下一笔写入立即按新策略执行（N3），且本 PUT 不删除任何历史行。
    invalidate_preferences_cache()
    llm_client.reset_cache()
    return _view(prefs)


@router.get("/cleanup/preview")
def cleanup_preview() -> Dict[str, Any]:
    """清理预览（只读）：逐表 expired_rows/total_rows + 分类 totals。"""
    store = get_cleanup_store()
    try:
        return store.cleanup_preview()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001  库异常要可诊断，而不是 500 裸栈
        raise HTTPException(status_code=500,
                            detail=f"隐私清理预览失败：{type(exc).__name__}: {exc}") from exc


@router.post("/cleanup")
def cleanup_execute(body: Optional[CleanupIn] = None) -> Dict[str, Any]:
    """执行清理（body 可省略 = 全类别、非 dry_run）；返回同预览结构 + removed。"""
    request = body or CleanupIn()
    store = get_cleanup_store()
    try:
        if request.dry_run:
            return store.cleanup_preview(categories=request.categories)
        return store.cleanup_expired(categories=request.categories)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500,
                            detail=f"隐私清理失败：{type(exc).__name__}: {exc}") from exc
