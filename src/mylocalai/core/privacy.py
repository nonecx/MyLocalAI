# -*- coding: utf-8 -*-
"""Local privacy preferences for persistence and external processing.

Only preferences are stored here; user text, evidence, and model payloads must
never be written to this file. Missing or corrupt configuration fails closed.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, Optional

__all__ = [
    "DATA_CATEGORIES",
    "DEFAULT_PREFERENCES",
    "PrivacyPreferences",
    "PrivacyAuthorizationError",
    "current_preferences",
    "default_path",
    "invalidate_preferences_cache",
    "load_preferences",
    "save_preferences",
]

DATA_CATEGORIES = ("results", "raw_input", "external_cache")
DEFAULT_PREFERENCES: Dict[str, Any] = {
    "schema_version": 1,
    "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
    "save_enabled": {"results": False, "raw_input": False, "external_cache": False},
    "external_processing_enabled": False,
    "external_processing_providers": [],
}

_LOCK = threading.RLock()
_PATH_ENV = "MYLOCALAI_PRIVACY_PREFERENCES_PATH"


class PrivacyAuthorizationError(PermissionError):
    """An external provider call was attempted without explicit authorization."""


class PrivacyPreferences:
    """Validated immutable-ish preference snapshot for one operation boundary."""

    def __init__(self, data: Dict[str, Any], path: Optional[Path] = None,
                 warning: str = "") -> None:
        self._data = data
        self.path = path
        self.warning = warning

    def as_dict(self) -> Dict[str, Any]:
        return json.loads(json.dumps(self._data))

    def save_enabled(self, category: str) -> bool:
        self._category(category)
        return bool(self._data["save_enabled"][category])

    def retention_days(self, category: str) -> int:
        self._category(category)
        return int(self._data["retention_days"][category])

    def persistence_decision(self, category: str) -> Dict[str, Any]:
        """Return one write-time decision; callers must not infer policy from defaults."""
        self._category(category)
        return {"allowed": self.save_enabled(category),
                "category": category,
                "retention_days": self.retention_days(category) if self.save_enabled(category) else None}

    def raw_input_allowed(self) -> bool:
        return self.save_enabled("raw_input")

    def result_allowed(self) -> bool:
        return self.save_enabled("results")

    def cache_allowed(self) -> bool:
        return self.save_enabled("external_cache")

    def external_allowed(self, provider: str) -> bool:
        if not isinstance(provider, str) or not provider.strip():
            return False
        return bool(self._data["external_processing_enabled"] and
                    provider in self._data["external_processing_providers"])

    def require_external(self, provider: str) -> None:
        if not self.external_allowed(provider):
            raise PrivacyAuthorizationError(
                f"External processing is disabled for provider {provider!r}; explicit authorization is required.")

    def allows_provider_url(self, provider: str, base_url: str) -> bool:
        """Treat configured loopback model endpoints as local; all others need consent."""
        from urllib.parse import urlsplit
        try:
            host = (urlsplit(str(base_url or "")).hostname or "").lower().rstrip(".")
        except ValueError:
            host = ""
        if host in {"localhost", "127.0.0.1", "::1"}:
            return True
        return self.external_allowed(provider)

    def require_provider(self, provider: str, base_url: str) -> None:
        if not self.allows_provider_url(provider, base_url):
            raise PrivacyAuthorizationError(
                f"External processing is disabled for provider {provider!r}; explicit authorization is required.")

    @staticmethod
    def _category(category: str) -> None:
        if category not in DATA_CATEGORIES:
            raise ValueError(f"unknown data category: {category}")


def default_path() -> Path:
    configured = (os.environ.get(_PATH_ENV) or "").strip()
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[3] / "data" / "privacy_preferences.json"


def _validated(raw: Any) -> Dict[str, Any]:
    # 错误文案一律中文（2026-12-07 UX P2：隐私 PUT 曾直接回英文 400，与全站中文
    # detail 口径不一致）。语义不变，仍 fail-closed。
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise ValueError("隐私偏好 schema 不受支持：需要 schema_version=1 的对象。")
    enabled = raw.get("save_enabled")
    retention = raw.get("retention_days")
    if not isinstance(enabled, dict) or not isinstance(retention, dict):
        raise ValueError("save_enabled 与 retention_days 必须是对象（类别 → 值）。")
    normalized = {
        "schema_version": 1,
        "save_enabled": {},
        "retention_days": {},
        "external_processing_enabled": raw.get("external_processing_enabled"),
        "external_processing_providers": raw.get("external_processing_providers"),
    }
    for category in DATA_CATEGORIES:
        if not isinstance(enabled.get(category), bool):
            raise ValueError(f"save_enabled.{category} 必须是布尔值（true/false）。")
        days = retention.get(category)
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise ValueError(f"retention_days.{category} 必须是正整数（保留天数 ≥ 1）。")
        max_days = 7 if category == "external_cache" else 3650
        if days > max_days:
            raise ValueError(f"retention_days.{category} 超过上限：最多 {max_days} 天。")
        normalized["save_enabled"][category] = enabled[category]
        normalized["retention_days"][category] = days
    if not isinstance(normalized["external_processing_enabled"], bool):
        raise ValueError("external_processing_enabled 必须是布尔值（true/false）。")
    providers = normalized["external_processing_providers"]
    if not isinstance(providers, list) or any(not isinstance(p, str) or not p.strip() for p in providers):
        raise ValueError("external_processing_providers 必须是提供方 ID 的字符串列表。")
    if len(providers) != len(set(providers)):
        raise ValueError("external_processing_providers 不能有重复的提供方 ID。")
    if not normalized["external_processing_enabled"] and providers:
        raise ValueError(
            "外部处理总开关关闭时不能保留授权提供方：请先打开「允许外部处理」，"
            "或把外部处理提供方列表清空（开关与列表必须一致）。")
    normalized["external_processing_providers"] = list(providers)
    return normalized


def load_preferences(path: Optional[object] = None) -> PrivacyPreferences:
    target = Path(path) if path is not None else default_path()
    if not target.exists():
        return PrivacyPreferences(json.loads(json.dumps(DEFAULT_PREFERENCES)), target)
    try:
        with target.open("r", encoding="utf-8") as stream:
            data = _validated(json.load(stream))
        return PrivacyPreferences(data, target)
    except Exception as exc:
        # Corrupt consent/preferences must not turn into implicit external authorization.
        return PrivacyPreferences(json.loads(json.dumps(DEFAULT_PREFERENCES)), target,
                                  f"privacy preferences invalid; fail-closed defaults applied: {type(exc).__name__}")


_CACHE_LOCK = threading.RLock()
# path 字符串 -> (文件签名, 快照)。签名 = (mtime_ns, size)，文件不存在记 (None, None)。
# 上限只为防御异常调用方传大量不同 path；超过即整体清空（缓存是可重建的）。
_CACHE: Dict[str, Any] = {}
_CACHE_MAX = 64


def _signature(target: Path) -> Any:
    try:
        stat = target.stat()
    except OSError:
        return (None, None)
    return (int(stat.st_mtime_ns), int(stat.st_size))


def invalidate_preferences_cache(path: Optional[object] = None) -> None:
    """Drop cached snapshots so the next read re-reads the preferences file.

    隐私 PUT 不必显式调用（save_preferences 已自动失效）；提供给"外部改了文件"
    或测试隔离的调用方。
    """
    with _CACHE_LOCK:
        if path is None:
            _CACHE.clear()
        else:
            _CACHE.pop(str(Path(path) if path is not None else default_path()), None)


def current_preferences(path: Optional[object] = None) -> PrivacyPreferences:
    """Fresh-enough preference snapshot for long-lived stores (N3/BUG-06).

    进程级单例（SessionStore / DossierService / PlatformRunner）不能只在构造时
    读一次：用户关掉开关后必须立刻影响后续写入。这里按文件签名（mtime/size）
    缓存——文件没变就不重复解析，变了（或 privacy PUT/显式失效）就返回新快照。
    语义与 load_preferences 完全一致（损坏/缺失一律 fail-closed 默认值）。
    """
    target = Path(path) if path is not None else default_path()
    key = str(target)
    signature = _signature(target)
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached is not None and cached[0] == signature:
            return cached[1]
    prefs = load_preferences(target)
    with _CACHE_LOCK:
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.clear()
        _CACHE[key] = (signature, prefs)
    return prefs


def save_preferences(raw: Any, path: Optional[object] = None) -> PrivacyPreferences:
    data = _validated(raw)
    target = Path(path) if path is not None else default_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_name, target)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    # 写入成功即让进程内的新鲜度缓存失效：下次 current_preferences() 必读到新值。
    invalidate_preferences_cache(target)
    return PrivacyPreferences(data, target)
