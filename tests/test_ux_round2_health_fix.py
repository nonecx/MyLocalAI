# -*- coding: utf-8 -*-
"""P0-1（2026-12-07 第三轮 UX）：健康状态必须反映上游真实可达性。

背景（UX 报告）：默认模型上游 503 时 `/api/health` 仍报 `llm.usable=true`，
顶栏 chip 绿色"服务运行中"，用户第一条消息就失败却看不到警示。
修复：llm_client 增加**零付费**可达性口径（最近一次真实调用结果优先，
其次带缓存的 `GET {base_url}/models` 探测），health 增 `llm.reachable`
与 `error_kind="unreachable"`，shell.js chip 变琥珀并给出可操作原因。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.llm import llm_client  # noqa: E402


class _FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class ReachabilityUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        llm_client.reset_reachability_cache()
        self.addCleanup(llm_client.reset_reachability_cache)

    def test_classify_upstream_failures(self):
        classify = llm_client._classify_call_failure
        self.assertEqual(
            classify("API 调用失败: InternalServerError: Error code: 503 - No available channel"),
            "unreachable")
        self.assertEqual(classify("API 调用失败: 504 Gateway Time-out"), "unreachable")
        self.assertEqual(classify("ConnectionResetError: [WinError 10054]"), "unreachable")
        self.assertEqual(
            classify('API 调用失败: Error code: 404 - Model "gpt-5.6-luna" is not supported'),
            "model_unsupported")
        # JSON 解析失败/空正文：服务端在，不算不可达（不能据此把 chip 变红）
        self.assertEqual(classify("模型返回无法解析的JSON"), "")
        self.assertEqual(classify(""), "")

    def test_probe_counts_any_http_response_as_reachable(self):
        with mock.patch.object(llm_client.urllib.request, "urlopen",
                               return_value=_FakeResponse()):
            info = llm_client._probe_http("https://gw.example/v1", "sk-x")
        self.assertTrue(info["reachable"])
        self.assertEqual(info["error_kind"], "")

        err = llm_client.urllib.error.HTTPError(
            "https://gw.example/v1/models", 401, "unauthorized", {}, None)
        with mock.patch.object(llm_client.urllib.request, "urlopen", side_effect=err):
            info = llm_client._probe_http("https://gw.example/v1", "")
        self.assertTrue(info["reachable"], "401 说明服务端可达，只是鉴权失败")

    def test_probe_connection_failure_is_unreachable(self):
        with mock.patch.object(llm_client.urllib.request, "urlopen",
                               side_effect=OSError("connection refused")):
            info = llm_client._probe_http("https://gw.example/v1", "sk-x")
        self.assertFalse(info["reachable"])
        self.assertEqual(info["error_kind"], "unreachable")
        self.assertIn("gw.example", info["detail"])

    def test_probe_is_cached_and_force_refreshes(self):
        probed = {"reachable": True, "detail": "HTTP 200", "error_kind": ""}
        with mock.patch.object(llm_client, "_config_diagnosis",
                               return_value=(True, "", "")), \
                mock.patch.object(llm_client, "_probe_http",
                                  return_value=dict(probed)) as probe:
            first = llm_client.probe_reachability()
            second = llm_client.probe_reachability()
            self.assertTrue(first["reachable"])
            self.assertFalse(first["cached"])
            self.assertTrue(second["cached"])
            self.assertEqual(probe.call_count, 1)
            llm_client.probe_reachability(force=True)
            self.assertEqual(probe.call_count, 2)

    def test_config_unusable_never_probes(self):
        with mock.patch.object(llm_client, "_config_diagnosis",
                               return_value=(False, "外部处理未授权", "privacy")), \
                mock.patch.object(llm_client, "_probe_http") as probe:
            info = llm_client.reachability()
        self.assertIsNone(info["reachable"])
        self.assertEqual(info["error_kind"], "privacy")
        probe.assert_not_called()

    def test_last_call_failure_wins_over_probe(self):
        with mock.patch.object(llm_client, "_config_diagnosis",
                               return_value=(True, "", "")), \
                mock.patch.object(llm_client, "_probe_http") as probe:
            llm_client.record_call_result(
                False, "new: API 调用失败: 503 - No available channel", "unreachable")
            info = llm_client.reachability()
        self.assertFalse(info["reachable"])
        self.assertEqual(info["source"], "last_call")
        self.assertEqual(info["error_kind"], "unreachable")
        self.assertIn("503", info["detail"])
        probe.assert_not_called()

    def test_last_call_success_means_reachable(self):
        with mock.patch.object(llm_client, "_config_diagnosis",
                               return_value=(True, "", "")), \
                mock.patch.object(llm_client, "_probe_http") as probe:
            llm_client.record_call_result(True, "模型调用成功")
            info = llm_client.reachability()
        self.assertTrue(info["reachable"])
        self.assertEqual(info["source"], "last_call")
        self.assertEqual(info["error_kind"], "")
        probe.assert_not_called()


class HealthEndpointTests(unittest.TestCase):
    """health 端点把可达性维度透出，且不影响 usable 的既有含义。"""

    @classmethod
    def setUpClass(cls) -> None:
        try:
            from fastapi.testclient import TestClient
            import mylocalai.web.app as webapp
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"无法导入 web app: {type(exc).__name__}: {exc}")
        cls.webapp = webapp
        cls.client = TestClient(webapp.app)

    def _health(self, *, usable, reach, kind=""):
        with mock.patch.object(self.webapp._llm_client, "validate_config",
                               return_value=(usable[0], usable[1])), \
                mock.patch.object(self.webapp._llm_client, "reachability",
                                  return_value=reach), \
                mock.patch.object(self.webapp._llm_client, "config_error_kind",
                                  return_value=kind), \
                mock.patch.object(self.webapp._llm_client, "get_provider",
                                  return_value="new"), \
                mock.patch.object(self.webapp._llm_client, "get_model",
                                  return_value="deepseek-v4.1-flash"), \
                mock.patch.object(self.webapp._llm_client, "get_base_url",
                                  return_value="http://gw.example/api/v1"):
            resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        return resp.json()

    def test_unreachable_upstream_marks_health_unreachable(self):
        body = self._health(
            usable=(True, ""),
            reach={"reachable": False, "detail": "new: 503 No available channel",
                   "error_kind": "unreachable", "source": "last_call", "cached": True})
        llm = body["llm"]
        self.assertTrue(llm["usable"])          # 配置仍然可用（语义不变）
        self.assertFalse(llm["reachable"])
        self.assertEqual(llm["error_kind"], "unreachable")
        self.assertIn("503", llm["error"])
        self.assertEqual(llm["reachable_source"], "last_call")
        self.assertTrue(llm["reachable_cached"])

    def test_reachable_upstream_keeps_green_shape(self):
        body = self._health(
            usable=(True, ""),
            reach={"reachable": True, "detail": "最近一次模型调用成功",
                   "error_kind": "", "source": "last_call", "cached": True})
        llm = body["llm"]
        self.assertTrue(llm["reachable"])
        self.assertEqual(llm["error_kind"], "")
        self.assertEqual(llm["error"], "")

    def test_shell_chip_covers_unreachable_state(self):
        shell = (ROOT / "src" / "mylocalai" / "web" / "static" / "shell.js").read_text(
            encoding="utf-8")
        self.assertIn('llm.reachable === false', shell)
        self.assertIn("上游模型不可达", shell)
        self.assertIn("status-chip warn", shell)


if __name__ == "__main__":
    unittest.main(verbosity=2)
