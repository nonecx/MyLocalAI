# -*- coding: utf-8 -*-
"""N11/N12 配置一致性 + N10 线程计量验证（修复计划阶段 0.8 / 契约 §4、§9）。

覆盖三件事（全部离线：模型注册表与密钥文件重定向到临时目录，HTTP 全部打桩）：

  1. **N11 enabled 生效**：
     - `llm_client.providers()` 的注册表覆盖保留 `enabled`；没有 models.json 时表与
       内置底表逐字节一致（规格 §0.4 不变量，金样本缓存键依赖它）；
     - `enabled=false` 的提供方不参与主链/备用链（零客户端构造、零外发），
       也不被 LangChain 适配层选为 first_available_provider；
     - 模型级 `enabled=false` 同样不被解析为当前模型；模型目录全部停用时不回退到
       providers.json 默认模型，调用链在隐私门之前就拦下；
     - `set_active` 拒绝停用提供方/模型并给中文原因（HTTP 侧由 web/models_api 的
       `_save` 翻成 400，接口级断言见 tests/test_models_api.py 新增用例）。
  2. **N12 删除提供方可回滚**：
     - 成功删除后两份文件都不含该提供方，同 pid 重建指向别处不复用旧密钥；
     - 第二次写盘失败（monkeypatch `_atomic_write_json`）时按备份还原两份文件，
       删除报错但配置仍是删除前状态；
     - 还原本身也失败时兜底清掉"配置里已无、密钥文件里还在"的孤儿密钥，
       不留可被同 pid 静默复用的凭据。
  3. **N10 usage 线程本地计量**：
     - 两线程各自 mark→record_usage→usage_since 不串账（全局快照仍累加）；
     - 真实调用链路（主尝试 / 参数被拒后的回落尝试 / 备用链）都经
       `_chat_raw_once._call` 的唯一计数点 `record_usage`，且只计真实返回的调用。

运行（项目根目录下）：
    .venv/Scripts/python.exe -X utf8 -m unittest tests.test_model_gate_fix -v
"""

from __future__ import annotations

import json
import os
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.llm import llm_cache          # noqa: E402
from mylocalai.llm import llm_client         # noqa: E402
from mylocalai.llm import model_registry as registry   # noqa: E402
from tests.test_llm_resilience import (      # noqa: E402
    HttpishError,
    _allow_external,
    _FakeClient,
)

# 真实 .env 里的提供方相关变量：逐个摘掉，保证"当前提供方/密钥/开关"只由本用例决定
_ENV_KEYS = (
    "LLM_PROVIDER", "LLM_FALLBACKS",
    "LONGCAT_API_KEY", "LONGCAT_MODEL", "LONGCAT_BASE_URL",
    "DEEPSEEK_API_KEY", "DEEPSEEK_MODEL", "DEEPSEEK_BASE_URL",
    "OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_BASE_URL",
    "EXAMPLE_API_KEY", "EXAMPLE_MODEL", "EXAMPLE_BASE_URL",
    "BETA_API_KEY", "BETA_MODEL",
)

_SECRET = "sk-gate-4be5ra91"


class GateTestBase(unittest.TestCase):
    """公共夹具：临时注册表/密钥/偏好三路径 + 清缓存 + 摘干净提供方环境变量。"""

    def setUp(self) -> None:
        self.tmp = TemporaryDirectory(prefix="model_gate_test_")
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.models_path = self.dir / "models.json"
        self.secrets_path = self.dir / "model_secrets.json"
        self.prefs_path = self.dir / "privacy_preferences.json"
        env_patch = mock.patch.dict(os.environ, {
            "MYLOCALAI_MODELS_PATH": str(self.models_path),
            "MYLOCALAI_MODEL_SECRETS_PATH": str(self.secrets_path),
            "MYLOCALAI_PRIVACY_PREFERENCES_PATH": str(self.prefs_path),
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)          # stop 时整份环境快照还原（含被摘掉的键）
        for name in _ENV_KEYS:
            os.environ.pop(name, None)
        llm_cache.clear()
        self.addCleanup(llm_cache.clear)
        llm_client.reset_cache()
        self.addCleanup(llm_client.reset_cache)
        registry.reset_cache()
        self.addCleanup(registry.reset_cache)
        llm_client.reset_usage()
        self.addCleanup(llm_client.reset_usage)

    # ---- 夹具工具 ----

    def make_provider(self, pid: str = "acme", **overrides) -> dict:
        payload = {
            "display_name": "示例网关",
            "base_url": "https://api.example.com/v1",
            "protocol": "openai",
            "key_env": "EXAMPLE_API_KEY",
            "enabled": True,
        }
        payload.update(overrides)
        return registry.upsert_provider(pid, payload)

    def make_model(self, pid: str = "acme", model_id: str = "acme-x", **overrides) -> dict:
        payload = {"id": model_id, "input_types": ["text"]}
        payload.update(overrides)
        return registry.upsert_model(pid, payload)

    def refresh(self) -> None:
        """注册表写完 / 环境变量改完后，让 llm_client 侧提供方表重新加载。"""
        llm_client.reset_cache()
        registry.reset_cache()

    def stored_providers(self) -> dict:
        return json.loads(self.models_path.read_text(encoding="utf-8"))["providers"]

    def stored_secrets(self) -> dict:
        if not self.secrets_path.exists():
            return {}
        return json.loads(self.secrets_path.read_text(encoding="utf-8"))["secrets"]


# ---------------------------------------------------------------------------
# N11：注册表侧的启用开关（active 模型解析 / set_active 校验）
# ---------------------------------------------------------------------------

class EnabledGateRegistryTests(GateTestBase):
    """模型注册表：停用的模型不再被解析为当前模型；set_active 拒绝停用目标。"""

    def test_active_model_skips_model_disabled_after_selection(self):
        """先选中、后停用：active() 解析到目录里第一个仍启用的模型，而不是继续用停用项。"""
        self.make_provider()
        self.make_model(model_id="m-off")
        self.make_model(model_id="m-on")
        registry.set_active("acme", "m-off")
        registry.upsert_model("acme", {"id": "m-off", "enabled": False})
        self.assertEqual(registry.active(), {"provider": "acme", "model": "m-on"})
        self.assertEqual(registry.runtime_resolution()["model"], "m-on")

    def test_active_model_is_none_when_only_model_disabled(self):
        """目录里唯一模型被停用：active() 如实返回 None，不硬塞一个停用模型。"""
        self.make_provider()
        self.make_model(model_id="only")
        registry.set_active("acme", "only")
        registry.upsert_model("acme", {"id": "only", "enabled": False})
        self.assertEqual(registry.active(), {"provider": "acme", "model": None})

    def test_builtin_default_model_disabled_falls_to_first_enabled(self):
        """内置默认模型被停用后：不再回退到 providers.json 声明的那个模型。"""
        registry.set_active("deepseek")
        registry.upsert_model("deepseek", {"id": "deepseek-chat", "enabled": False})
        registry.upsert_model("deepseek", {"id": "deepseek-reasoner"})
        self.assertEqual(registry.active(), {"provider": "deepseek",
                                             "model": "deepseek-reasoner"})

    def test_set_active_rejects_disabled_provider_with_chinese_reason(self):
        self.make_provider("acme", enabled=False)
        with self.assertRaises(registry.ModelRegistryError) as ctx:
            registry.set_active("acme")
        message = str(ctx.exception)
        self.assertIn("停用", message)
        self.assertIn("启用", message)
        self.assertIn("acme", message)

    def test_set_active_rejects_disabled_model_with_chinese_reason(self):
        self.make_provider()
        self.make_model(model_id="acme-off", enabled=False)
        with self.assertRaises(registry.ModelRegistryError) as ctx:
            registry.set_active("acme", "acme-off")
        message = str(ctx.exception)
        self.assertIn("acme-off", message)
        self.assertIn("停用", message)
        self.assertIn("启用", message)

    def test_set_active_still_allows_provider_without_models(self):
        """既有行为保持：没有模型目录的自定义提供方仍可设为当前（模型解析为空）。"""
        self.make_provider()
        registry.set_active("acme")
        self.assertEqual(registry.active(), {"provider": "acme", "model": None})

    def test_set_active_allows_model_outside_catalog(self):
        """目录外模型（历史配置）不按"停用"处理：保持照用口径，不误伤老配置。"""
        self.make_provider()
        registry.set_active("acme", "legacy-model")
        self.assertEqual(registry.active(), {"provider": "acme", "model": "legacy-model"})


# ---------------------------------------------------------------------------
# N11：llm_client 侧——停用提供方/模型不参与主链与备用链（零外发）
# ---------------------------------------------------------------------------

class EnabledGateLlmClientTests(GateTestBase):
    """llm_client：注册表覆盖的 enabled 真正约束调用链（主链 / 备用链 / 适配层）。"""

    def test_no_registry_file_keeps_builtin_table_byte_identical(self):
        """没有 models.json 时不得出现 enabled 键（规格 §0.4 逐字节不变量）。"""
        self.assertFalse(self.models_path.exists())
        self.assertEqual(llm_client.providers(), llm_client._BUILTIN_PROVIDERS)
        for spec in llm_client.providers().values():
            self.assertNotIn("enabled", spec)

    def test_provider_table_preserves_enabled_flag(self):
        self.make_provider("acme", enabled=False)
        self.refresh()
        table = llm_client.providers()
        self.assertIs(False, table["acme"]["enabled"])
        self.assertIs(True, table["longcat"]["enabled"])
        self.assertIn("停用", llm_client._provider_blocked_reason("acme", table["acme"]))
        self.assertEqual("", llm_client._provider_blocked_reason("longcat", table["longcat"]))

    def test_disabled_primary_zero_call_and_fallback_takes_over(self):
        """主提供方停用：不构造客户端、不外发；备用链照常接管并返回结果。"""
        self.make_provider("acme")
        self.make_model()
        registry.set_active("acme", "acme-x")
        registry.set_secret("acme", "sk-acme")
        self.make_provider("beta", base_url="https://beta.example.com/v1",
                           key_env="BETA_API_KEY")
        self.make_model("beta", model_id="beta-x")
        registry.set_secret("beta", "sk-beta")
        # 选中后再停用（模拟用户先把 acme 设为当前、再关掉它的启用开关）
        self.make_provider("acme", enabled=False)
        self.refresh()
        os.environ["LLM_FALLBACKS"] = "beta"
        self.refresh()

        backup = _FakeClient(reply='{"ok": "beta"}')
        built = []
        primary_clients = []

        def fake_create_client():
            primary_clients.append("primary")
            return None

        def fake_client_for(provider, max_retries=None):
            built.append((provider, max_retries))
            return backup if provider == "beta" else None

        with mock.patch.object(llm_client, "create_client", side_effect=fake_create_client), \
             mock.patch.object(llm_client, "_client_for", side_effect=fake_client_for), \
             mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_allow_external("acme", "beta")):
            obj, err = llm_client.chat_json("系统", "N11-主停用备用接管")
        self.assertEqual(err, "", err)
        self.assertEqual(obj, {"ok": "beta"}, "结果应来自启用的备用提供方")
        self.assertEqual(primary_clients, [], "停用主提供方不得构造客户端（零调用）")
        self.assertEqual(built, [("beta", None)], "只有启用的备用提供方被构造")
        self.assertEqual(llm_client.usage_snapshot()["requests"], 1)

    def test_all_providers_disabled_zero_call_and_zero_outbound(self):
        """主链与备用链都停用：零客户端、零隐私门读取、零外发，错误里逐家说明。"""
        self.make_provider("acme")
        self.make_model()
        registry.set_active("acme", "acme-x")
        self.make_provider("beta", base_url="https://beta.example.com/v1",
                           key_env="BETA_API_KEY")
        self.make_model("beta", model_id="beta-x")
        self.make_provider("acme", enabled=False)
        self.make_provider("beta", enabled=False)
        self.refresh()
        os.environ["LLM_FALLBACKS"] = "beta"
        os.environ["EXAMPLE_API_KEY"] = "sk-acme"
        os.environ["BETA_API_KEY"] = "sk-beta"
        self.refresh()
        before = llm_client.usage_snapshot()

        def privacy_must_not_be_called(*_args, **_kwargs):
            raise AssertionError("停用提供方应在隐私门之前被拦下")

        with mock.patch.object(llm_client, "create_client") as create, \
             mock.patch.object(llm_client, "_client_for") as client_for, \
             mock.patch("mylocalai.core.privacy.load_preferences",
                        side_effect=privacy_must_not_be_called):
            content, err = llm_client._chat_raw_providers("系统", "N11-全停用", 0.0, 64)
        self.assertEqual(content, "")
        self.assertIn("acme", err)
        self.assertIn("beta", err)
        self.assertIn("已停用", err)
        create.assert_not_called()
        client_for.assert_not_called()
        self.assertEqual(llm_client.usage_snapshot(), before, "零调用不得改变用量计数")

    def test_disabled_fallback_is_skipped_after_primary_failure(self):
        """主提供方失败后，停用的备用方不得被构造/调用（错误里说明它已停用）。"""
        os.environ["LLM_PROVIDER"] = "longcat"
        os.environ["LONGCAT_API_KEY"] = "sk-longcat"
        self.make_provider("beta", base_url="https://beta.example.com/v1",
                           key_env="BETA_API_KEY", enabled=False)
        self.refresh()
        os.environ["LLM_FALLBACKS"] = "beta"
        self.refresh()
        primary = _FakeClient(error=HttpishError(500, "primary 5xx"))
        built = []

        def fake_client_for(provider, max_retries=None):
            built.append(provider)
            return None

        with mock.patch.object(llm_client, "create_client", return_value=primary), \
             mock.patch.object(llm_client, "_client_for", side_effect=fake_client_for), \
             mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_allow_external("longcat", "beta")):
            obj, err = llm_client.chat_json("系统", "N11-备用停用")
        self.assertIsNone(obj)
        self.assertIn("longcat", err)
        self.assertIn("beta", err)
        self.assertIn("已停用", err)
        self.assertEqual(built, [], "停用备用方不应被构造客户端")

    def test_model_catalog_all_disabled_blocks_provider_call(self):
        """提供方启用但模型全部停用：解析不到模型，零调用并如实说明。"""
        self.make_provider()
        self.make_model(model_id="acme-x")
        registry.set_active("acme", "acme-x")
        registry.set_secret("acme", "sk-acme")
        registry.upsert_model("acme", {"id": "acme-x", "enabled": False})
        self.refresh()
        llm_client.config_error()          # 先跑一遍解析（缓存口径）
        self.assertIn("没有启用的模型", llm_client.config_error())
        self.assertIsNone(llm_client.first_available_provider(),
                          "模型全停用的提供方即使有密钥也不该被适配层选中")
        before = llm_client.usage_snapshot()
        with mock.patch.object(llm_client, "create_client") as create, \
             mock.patch.object(llm_client, "_client_for") as client_for:
            content, err = llm_client._chat_raw_providers("系统", "N11-模型全停用", 0.0, 64)
        self.assertEqual(content, "")
        self.assertIn("没有启用的模型", err)
        create.assert_not_called()
        client_for.assert_not_called()
        self.assertEqual(llm_client.usage_snapshot(), before)

    def test_first_available_provider_skips_disabled(self):
        """适配层口径：停用提供方即使配了密钥也不被选中；启用后才可选。"""
        self.make_provider("acme", enabled=False)
        self.make_model()
        registry.set_secret("acme", "sk-acme")
        os.environ["LLM_PROVIDER"] = "longcat"
        os.environ["LLM_FALLBACKS"] = "acme"
        self.refresh()
        self.assertIsNone(llm_client.first_available_provider())
        self.make_provider("acme", enabled=True)
        self.refresh()
        self.assertEqual(llm_client.first_available_provider(), "acme")

    def test_diagnosis_reports_disabled_before_privacy_or_key(self):
        """健康诊断顺序：停用排在最前（否则会被误报成未授权/未配密钥）。"""
        self.make_provider("acme")
        self.make_model()
        registry.set_active("acme", "acme-x")
        registry.set_secret("acme", "sk-acme")
        self.make_provider("acme", enabled=False)   # 选中后再停用（模拟用户关掉启用开关）
        self.refresh()
        with mock.patch("mylocalai.core.privacy.load_preferences",
                        side_effect=AssertionError("停用提供方不该走到隐私门")):
            ok, detail, kind = llm_client._config_diagnosis()
        self.assertFalse(ok)
        self.assertIn("停用", detail)
        self.assertEqual(kind, "unknown")
        self.assertEqual(llm_client.config_error_kind(), "unknown")


# ---------------------------------------------------------------------------
# N12：删除提供方 = 两份文件的可回滚事务
# ---------------------------------------------------------------------------

class ProviderDeletionAtomicityTests(GateTestBase):
    """models.json 与 model_secrets.json 的删除收敛为可回滚流程，失败不留可复用凭据。"""

    def _seed(self) -> None:
        self.make_provider("acme")
        self.make_model()
        registry.set_active("acme", "acme-x")
        registry.set_secret("acme", _SECRET)
        self.refresh()

    def test_successful_delete_removes_both_and_recreate_does_not_reuse_secret(self):
        self._seed()
        self.assertTrue(registry.delete_provider("acme"))
        self.assertNotIn("acme", self.stored_providers())
        self.assertNotIn("acme", self.stored_secrets())
        # 同 pid 重建、指向别处提供方：不得静默复用旧密钥
        self.make_provider("acme", base_url="https://elsewhere.example.com/v1",
                           key_env="EXAMPLE_API_KEY")
        self.refresh()
        self.assertFalse(registry.key_status("acme")["set"])
        self.assertEqual(registry.key_status("acme")["source"], "none")
        self.assertEqual(registry.provider_secret("acme"), ("", "none"))
        self.assertNotIn("acme", self.stored_secrets())

    def test_second_write_failure_rolls_back_both_files(self):
        """monkeypatch 让第二次写盘抛错：删除失败，但两份文件按备份还原。"""
        self._seed()
        models_before = self.models_path.read_bytes()
        secrets_before = self.secrets_path.read_bytes()
        real_write = registry._atomic_write_json
        calls = {"n": 0}

        def flaky(target, data, private=False):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("模拟第二个文件写失败")
            return real_write(target, data, private)

        with mock.patch.object(registry, "_atomic_write_json", side_effect=flaky):
            with self.assertRaises(OSError) as ctx:
                registry.delete_provider("acme")
        message = str(ctx.exception)
        self.assertIn("模拟第二个文件写失败", message)
        self.assertIn("还原", message)
        self.assertEqual(calls["n"], 2, "失败点必须是第二次写盘")
        self.assertEqual(self.models_path.read_bytes(), models_before,
                         "models.json 必须还原到删除前字节")
        self.assertEqual(self.secrets_path.read_bytes(), secrets_before,
                         "密钥文件必须还原到删除前字节")
        self.refresh()
        self.assertIsNotNone(registry.provider_view("acme"), "删除失败后提供方应仍在")
        self.assertTrue(registry.key_status("acme")["set"], "删除失败后密钥应仍可用")

    def test_first_write_failure_changes_nothing(self):
        self._seed()
        models_before = self.models_path.read_bytes()
        secrets_before = self.secrets_path.read_bytes()
        with mock.patch.object(registry, "_atomic_write_json",
                               side_effect=OSError("模拟第一个文件写失败")):
            with self.assertRaises(OSError):
                registry.delete_provider("acme")
        self.assertEqual(self.models_path.read_bytes(), models_before)
        self.assertEqual(self.secrets_path.read_bytes(), secrets_before)
        self.refresh()
        self.assertIsNotNone(registry.provider_view("acme"))
        self.assertTrue(registry.key_status("acme")["set"])

    def test_rollback_failure_never_leaves_orphan_secret(self):
        """最坏情形：配置已写掉、还原配置也失败 → 兜底清掉孤儿密钥，同 pid 重建不复用。"""
        self._seed()
        real_json = registry._atomic_write_json
        real_bytes = registry._atomic_write_bytes
        calls = {"n": 0}

        def second_write_fails_after_persist(target, data, private=False):
            calls["n"] += 1
            if calls["n"] == 2:
                text = (data if isinstance(data, (bytes, bytearray))
                        else (json.dumps(data, ensure_ascii=False, indent=2) + "\n")).encode("utf-8")
                real_bytes(target, text, private=private)   # 配置真的写掉了（模拟 replace 后报错）
                raise OSError("模拟配置写成功后报错")
            return real_json(target, data, private)

        def models_restore_fails(target, data, private=False):
            if Path(target) == self.models_path:
                raise OSError("模拟还原模型配置失败")
            return real_bytes(target, data, private=private)

        with mock.patch.object(registry, "_atomic_write_json",
                               side_effect=second_write_fails_after_persist), \
             mock.patch.object(registry, "_atomic_write_bytes",
                               side_effect=models_restore_fails):
            with self.assertRaises(OSError) as ctx:
                registry.delete_provider("acme")
        self.assertIn("还原配置失败", str(ctx.exception))
        # 组合风险：配置里已经没有该提供方，密钥文件里也不能再留着它
        self.assertNotIn("acme", self.stored_providers())
        self.assertNotIn("acme", self.stored_secrets(),
                         "删除失败后不得留下可被同 pid 重建静默复用的残留密钥")
        self.refresh()
        self.make_provider("acme", base_url="https://elsewhere.example.com/v1")
        self.refresh()
        self.assertEqual(registry.key_status("acme")["source"], "none")

    def test_delete_unknown_provider_does_not_touch_files(self):
        self._seed()
        models_before = self.models_path.read_bytes()
        secrets_before = self.secrets_path.read_bytes()
        self.assertFalse(registry.delete_provider("ghost"))
        self.assertEqual(self.models_path.read_bytes(), models_before)
        self.assertEqual(self.secrets_path.read_bytes(), secrets_before)


# ---------------------------------------------------------------------------
# N10：usage 线程本地计量（不串账）+ 计数点覆盖
# ---------------------------------------------------------------------------

class UsageThreadIsolationTests(GateTestBase):
    """`usage_mark/usage_since/usage_reset` 线程本地：并发回合互不串账。"""

    def test_two_threads_mark_record_since_do_not_cross(self):
        barrier = threading.Barrier(2)
        results = {}
        errors = []

        def worker(label: str, tokens: int) -> None:
            try:
                llm_client.usage_reset()
                mark = llm_client.usage_mark()
                barrier.wait(timeout=5)          # 两边都 mark 完再记账，最大化交错
                llm_client.record_usage(requests=1, tokens=tokens)
                barrier.wait(timeout=5)
                results[label] = llm_client.usage_since(mark)
            except Exception as exc:  # noqa: BLE001  线程内异常收集后统一断言
                errors.append(exc)

        before = llm_client.usage_snapshot()
        threads = [threading.Thread(target=worker, args=("a", 11), name="usage-a"),
                   threading.Thread(target=worker, args=("b", 37), name="usage-b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertEqual(results["a"], {"requests": 1, "tokens": 11},
                         "线程 a 的 usage_since 只能看到自己的记账")
        self.assertEqual(results["b"], {"requests": 1, "tokens": 37},
                         "线程 b 的 usage_since 只能看到自己的记账")
        snapshot = llm_client.usage_snapshot()
        self.assertEqual(snapshot["requests"], before["requests"] + 2,
                         "进程全局计数仍如实累加")
        self.assertEqual(snapshot["tokens"], before["tokens"] + 48)

    def test_real_chain_usage_is_thread_scoped(self):
        """两个线程各走一次真实链路：主链成功 / 主 5xx 后备用链接管，各自只记 1 次。"""
        os.environ["LLM_PROVIDER"] = "longcat"
        os.environ["LONGCAT_API_KEY"] = "sk-longcat"
        os.environ["LLM_FALLBACKS"] = "openai"
        os.environ["OPENAI_API_KEY"] = "sk-openai"
        self.refresh()
        clients = {
            "usage-primary-ok": {"primary": _FakeClient(reply="primary-ok")},
            "usage-backup-takeover": {"primary": _FakeClient(error=HttpishError(500)),
                                      "backup": _FakeClient(reply="backup-ok")},
        }

        def fake_create_client():
            return clients[threading.current_thread().name]["primary"]

        def fake_client_for(provider, max_retries=None):
            data = clients[threading.current_thread().name]
            return data.get("backup") if provider == "openai" else None

        results = {}
        errors = []

        def worker(label: str) -> None:
            try:
                llm_client.usage_reset()
                mark = llm_client.usage_mark()
                content, err = llm_client.chat_text("系统", f"计量探针-{label}")
                results[label] = {"text": content, "err": err,
                                  "since": llm_client.usage_since(mark)}
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        before = llm_client.usage_snapshot()
        with mock.patch.object(llm_client, "create_client", side_effect=fake_create_client), \
             mock.patch.object(llm_client, "_client_for", side_effect=fake_client_for), \
             mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_allow_external("longcat", "openai")):
            threads = [threading.Thread(target=worker, args=("primary-ok",),
                                        name="usage-primary-ok"),
                       threading.Thread(target=worker, args=("backup-takeover",),
                                        name="usage-backup-takeover")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
        self.assertEqual(errors, [])
        self.assertEqual(results["primary-ok"]["err"], "")
        self.assertEqual(results["primary-ok"]["text"], "primary-ok")
        self.assertEqual(results["backup-takeover"]["err"], "")
        self.assertEqual(results["backup-takeover"]["text"], "backup-ok")
        self.assertEqual(results["primary-ok"]["since"], {"requests": 1, "tokens": 0},
                         "主链成功：本线程只记 1 次真实调用")
        self.assertEqual(results["backup-takeover"]["since"], {"requests": 1, "tokens": 0},
                         "备用链接管：失败的主尝试不计，只记真正返回的备用调用")
        snapshot = llm_client.usage_snapshot()
        self.assertEqual(snapshot["requests"], before["requests"] + 2)

    def test_param_rejection_fallback_attempt_counts_once(self):
        """参数被拒后的回落尝试同样走唯一计数点：只计真实返回的那一次。"""
        os.environ["LLM_PROVIDER"] = "longcat"
        os.environ["LONGCAT_API_KEY"] = "sk-longcat"
        self.refresh()
        rejected = _FakeClient(error=HttpishError(400, "unknown extra_body"))
        fallback_ok = _FakeClient(reply='{"ok": 3}')
        used = []

        def fake_client_for(provider, max_retries=None):
            used.append(provider)
            return fallback_ok

        llm_client.usage_reset()
        mark = llm_client.usage_mark()
        with mock.patch.object(llm_client, "create_client", return_value=rejected), \
             mock.patch.object(llm_client, "_client_for", side_effect=fake_client_for), \
             mock.patch("mylocalai.core.privacy.load_preferences",
                        return_value=_allow_external("longcat")):
            obj, err = llm_client.chat_json("系统", "参数回落计量探针")
        self.assertEqual(err, "")
        self.assertEqual(obj, {"ok": 3})
        self.assertEqual(used, ["longcat"], "回落客户端应经 _client_for 构造")
        self.assertEqual(rejected.completions.calls, 1)
        self.assertEqual(fallback_ok.completions.calls, 1)
        self.assertEqual(llm_client.usage_since(mark), {"requests": 1, "tokens": 0},
                         "被拒的首次尝试不计费；真实返回的回落尝试计 1")
        self.assertEqual(llm_client.empty_content_streak(), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
