# -*- coding: utf-8 -*-
"""跨档案工作区防护（v6 多 Profile 分家，2026-11-20；BUG-14/26 fail-closed，2026-12-06）。

对话里带档案号的工具（get_dossier / export_card / recheck_dossier / read_opinions /
deep_read / compare_dossiers）在动手之前都要过这里：档案**不存在**与档案**属于别的工作区**
对外是同一种回答——"档案 #X 不存在"。不泄露别的工作区有哪些档案号，也不让一个工作区的
写入路径（recheck）落到别的工作区的档案上。

身份来源（守卫生效的前提）：
  - 正常回合由 loop 每回合注入 ctx.profile_id / ctx.profile_scope_known /
    ctx.legacy_unscoped_profile；
  - ctx.profile_scope_known 缺省（旧的直接 handler 单测/旧装配）→ 与加角色分家前逐位
    一致：不检查（显式兼容面，生产 loop 恒注入，不放宽生产路径）；
  - ctx.profile_scope_known=False 表示**会话归属解析失败**；此时或 profile_id=None 时，
    除非显式打开 legacy_unscoped_profile（仅测试注入的旧替身开关），一律拒绝——
    **绝不把 profile_id=None 当通行证**（BUG-14/26：解析异常不得 fail-open）。
"""

from __future__ import annotations

from typing import Any, Tuple

__all__ = ["dossier_visible", "profile_scope_unresolved_message"]

#: 会话身份解析失败时的安全降级文案（err 非空 → 调用方按"读取失败"降级、如实展示）。
_UNRESOLVED_TEMPLATE = (
    "已拒绝访问档案 #{id}：会话工作区归属无法确认（{reason}），"
    "按安全策略不放行跨档案读取。")


def profile_scope_unresolved_message(dossier_id: Any, reason: str = "") -> str:
    """身份无法确认时给用户的安全降级说明（不含别的工作区信息）。"""
    try:
        did = int(dossier_id)
    except (TypeError, ValueError):
        did = 0
    return _UNRESOLVED_TEMPLATE.format(id=did, reason=(reason or "会话归属解析失败"))


def dossier_visible(ctx: Any, dossier_id: int) -> Tuple[bool, str]:
    """档案存在且属于当前会话所在工作区 → (True, "")。

    返回 (visible, err)：err 非空表示**读取失败/身份无法确认**（调用方按"读取失败"
    降级，不按"不存在"处理）；err 为空且 visible=False 表示"不存在或不属于当前工作区"
    （调用方按不存在处理）。任何形状异常都按"不存在"处理，绝不抛。
    """
    try:
        row = ctx.dossiers.store.get_dossier(int(dossier_id))
    except Exception as exc:  # noqa: BLE001  库故障折成错误串，由调用方降级
        return False, f"{type(exc).__name__}: {exc}"
    if not row:
        return False, ""
    profile_id = getattr(ctx, "profile_id", None)
    legacy = bool(getattr(ctx, "legacy_unscoped_profile", False))
    scope_known = getattr(ctx, "profile_scope_known", None)
    if profile_id is None:
        if legacy:
            return True, ""   # 显式旧替身开关（仅测试注入）：不检查，逐位不变
        if scope_known is None:
            return True, ""   # 旧装配/直接 handler 单测（ctx 未注入身份）：逐位不变
        # 生产路径：解析失败（False）或会话确实没有归属（True 且 None）都不放行。
        return False, profile_scope_unresolved_message(dossier_id)
    row_profile = row.get("profile_id") if isinstance(row, dict) else None
    if row_profile is None:
        return True, ""   # v6 迁移前的存量行（migrate 已回填，这里双保险放行）
    try:
        return int(row_profile) == int(profile_id), ""
    except (TypeError, ValueError):
        return False, ""
