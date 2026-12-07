# -*- coding: utf-8 -*-
"""2026-12-07 第三轮 UX 的两个小修复的隔离测试。

- P2-9：隐私偏好校验/ PUT 的错误文案改中文（原来会露出英文 400）。
- P2-12：模型配置 GET→PUT 原样回环（view 里带 is_active 等派生字段）应 200，
  而不是 400「不接受的字段」。
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.core.privacy import DEFAULT_PREFERENCES, _validated  # noqa: E402


def _invalid_prefs() -> dict:
    raw = json.loads(json.dumps(DEFAULT_PREFERENCES))
    raw["external_processing_enabled"] = False
    raw["external_processing_providers"] = ["public-search"]
    return raw


class PrivacyPreferenceChineseErrorTests(unittest.TestCase):
    def test_validated_errors_are_chinese(self):
        with self.assertRaises(ValueError) as ctx:
            _validated(_invalid_prefs())
        message = str(ctx.exception)
        self.assertIn("外部处理总开关", message)
        self.assertNotIn("providers cannot be authorized", message)

    def test_put_invalid_combo_returns_chinese_400(self):
        try:
            from fastapi.testclient import TestClient
            import mylocalai.web.app as webapp
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        with TemporaryDirectory() as tmp:
            prefs_path = Path(tmp) / "privacy_preferences.json"
            with mock.patch.dict(os.environ, {
                "MYLOCALAI_PRIVACY_PREFERENCES_PATH": str(prefs_path)}):
                response = TestClient(webapp.app).put(
                    "/api/privacy/preferences", json=_invalid_prefs())
        self.assertEqual(400, response.status_code, response.text)
        detail = response.json().get("detail") or ""
        self.assertIn("外部处理总开关", detail)
        self.assertNotIn("providers cannot be authorized", detail)


class ModelViewRoundtripTests(unittest.TestCase):
    """GET /api/models 的 view 原样 PUT 回去必须成功（读→改→存是设置面板的自然用法）。"""

    @classmethod
    def setUpClass(cls) -> None:
        try:
            from fastapi.testclient import TestClient
            import mylocalai.web.app as webapp
            from mylocalai.llm import model_registry
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        cls.TestClient = TestClient
        cls.client = TestClient(webapp.app)
        cls.registry = model_registry

    def setUp(self) -> None:
        self.tmp = TemporaryDirectory(prefix="ux_roundtrip_")
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {
            "MYLOCALAI_MODELS_PATH": str(root / "models.json"),
            "MYLOCALAI_MODEL_SECRETS_PATH": str(root / "model_secrets.json"),
            "MYLOCALAI_PRIVACY_PREFERENCES_PATH": str(root / "privacy.json"),
            "MYLOCALAI_SKILLS_PREFERENCES_PATH": str(root / "skills.json"),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.registry.reset_cache()
        self.addCleanup(self.registry.reset_cache)

    def _view(self, pid: str) -> dict:
        payload = self.client.get("/api/models").json()
        return next(view for view in payload["providers"] if view["id"] == pid)

    def test_provider_view_put_roundtrip(self):
        created = self.client.post("/api/models/providers", json={
            "id": "acme",
            "display_name": "Acme",
            "base_url": "https://acme.example/v1",
            "protocol": "openai",
            "key_env": "ACME_API_KEY",
            "enabled": True,
            "models": [{"id": "acme-model", "display_name": "acme-model", "enabled": True}],
        })
        self.assertEqual(200, created.status_code, created.text)
        self.client.post("/api/models/providers/acme/activate", json={"model": "acme-model"})
        view = self._view("acme")
        # 真实 view 一定带这些派生字段（is_active 正是第三轮 UX 触发 400 的字段）
        self.assertIn("is_active", view)
        self.assertIn("api_key_set", view)
        resp = self.client.put("/api/models/providers/acme", json=view)
        self.assertEqual(200, resp.status_code, resp.text)
        again = self._view("acme")
        self.assertEqual(again["display_name"], "Acme")
        self.assertEqual([m["id"] for m in again["models"]], ["acme-model"])

    def test_unknown_field_still_rejected(self):
        created = self.client.post("/api/models/providers", json={
            "id": "acme2",
            "display_name": "Acme2",
            "base_url": "https://acme2.example/v1",
        })
        self.assertEqual(200, created.status_code, created.text)
        view = self._view("acme2")
        view["definitely_not_a_field"] = 1
        resp = self.client.put("/api/models/providers/acme2", json=view)
        self.assertEqual(400, resp.status_code, resp.text)
        self.assertIn("不接受的字段", resp.json().get("detail") or "")

    def test_model_entry_view_put_roundtrip(self):
        """模型条目级：view 里的 is_active 也要被忽略（P2 原始报错路径 models[0].is_active）。"""
        created = self.client.post("/api/models/providers", json={
            "id": "acme3",
            "display_name": "Acme3",
            "base_url": "https://acme3.example/v1",
            "models": [{"id": "m1", "display_name": "m1", "enabled": True}],
        })
        self.assertEqual(200, created.status_code, created.text)
        self.client.post("/api/models/providers/acme3/activate", json={"model": "m1"})
        view = self._view("acme3")
        self.assertTrue(any(m.get("is_active") for m in view["models"]))
        resp = self.client.put("/api/models/providers/acme3", json=view)
        self.assertEqual(200, resp.status_code, resp.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
