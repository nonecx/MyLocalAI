# -*- coding: utf-8 -*-
"""隐私偏好新鲜度（N3 / BUG-06 基础设施）的隔离测试。

覆盖本轮新增的 core.privacy.current_preferences / invalidate_preferences_cache：
长生命周期存储（SessionStore / DossierService / PlatformRunner）不再只在构造时
读一次偏好，而是每个写决策点现取；文件变更或 privacy PUT 后必须立刻生效。
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from mylocalai.core import privacy


def _prefs(**overrides):
    data = {
        "schema_version": 1,
        "save_enabled": {"results": False, "raw_input": False, "external_cache": False},
        "retention_days": {"results": 90, "raw_input": 30, "external_cache": 7},
        "external_processing_enabled": False,
        "external_processing_providers": [],
    }
    for category, value in overrides.items():
        if category in ("results", "raw_input", "external_cache"):
            data["save_enabled"][category] = bool(value)
        else:
            data[category] = value
    return data


class PrivacyFreshnessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "privacy_preferences.json"
        self._env_name = "MYLOCALAI_PRIVACY_PREFERENCES_PATH"
        self._old_env = os.environ.get(self._env_name)
        os.environ[self._env_name] = str(self.path)
        privacy.invalidate_preferences_cache()

    def tearDown(self):
        if self._old_env is None:
            os.environ.pop(self._env_name, None)
        else:
            os.environ[self._env_name] = self._old_env
        privacy.invalidate_preferences_cache()
        self._tmp.cleanup()

    def test_missing_file_falls_back_to_fail_closed_defaults(self):
        prefs = privacy.current_preferences()
        self.assertFalse(prefs.raw_input_allowed())
        self.assertFalse(prefs.result_allowed())
        self.assertFalse(prefs.cache_allowed())
        self.assertEqual(prefs.warning, "")

    def test_save_then_current_reads_new_values(self):
        privacy.current_preferences()  # 先建立缓存
        privacy.save_preferences(_prefs(raw_input=True))
        self.assertTrue(privacy.current_preferences().raw_input_allowed())

    def test_external_file_change_is_detected_by_signature(self):
        privacy.save_preferences(_prefs(raw_input=False))
        self.assertFalse(privacy.current_preferences().raw_input_allowed())

        # 模拟"别的进程改了偏好文件"：直接写文件并强制不同的 mtime
        changed = _prefs(raw_input=True)
        changed["retention_days"]["raw_input"] = 31
        with self.path.open("w", encoding="utf-8") as stream:
            json.dump(changed, stream)
        stat = self.path.stat()
        os.utime(self.path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))

        refreshed = privacy.current_preferences()
        self.assertTrue(refreshed.raw_input_allowed())
        self.assertEqual(refreshed.retention_days("raw_input"), 31)

    def test_explicit_invalidation_forces_reread(self):
        privacy.save_preferences(_prefs(raw_input=False))
        self.assertFalse(privacy.current_preferences().raw_input_allowed())

        changed = _prefs(raw_input=True)
        with self.path.open("w", encoding="utf-8") as stream:
            json.dump(changed, stream)
        # 签名可能因 mtime 粒度未变；显式失效后必须重读
        privacy.invalidate_preferences_cache()
        self.assertTrue(privacy.current_preferences().raw_input_allowed())

    def test_corrupt_file_fails_closed_with_warning(self):
        self.path.write_text("{ not json", encoding="utf-8")
        prefs = privacy.current_preferences()
        self.assertFalse(prefs.raw_input_allowed())
        self.assertFalse(prefs.external_allowed("public-search"))
        self.assertIn("fail-closed", prefs.warning)

    def test_cache_is_keyed_per_path_and_explicit_path_wins(self):
        other = Path(self._tmp.name) / "other.json"
        privacy.save_preferences(_prefs(raw_input=True))
        privacy.save_preferences(_prefs(raw_input=False), other)
        self.assertTrue(privacy.current_preferences().raw_input_allowed())
        self.assertFalse(privacy.current_preferences(other).raw_input_allowed())
        # 两个路径互不污染
        self.assertTrue(privacy.current_preferences().raw_input_allowed())

    def test_corrupt_external_processing_is_denied(self):
        data = _prefs()
        data["external_processing_enabled"] = True
        data["external_processing_providers"] = ["public-search"]
        privacy.save_preferences(data)
        self.assertTrue(privacy.current_preferences().external_allowed("public-search"))
        # 把文件改坏后必须回到 fail-closed（不得沿用上一次的内存快照）
        self.path.write_text("[1,2,3]", encoding="utf-8")
        privacy.invalidate_preferences_cache()
        self.assertFalse(privacy.current_preferences().external_allowed("public-search"))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
