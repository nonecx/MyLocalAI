# -*- coding: utf-8 -*-
"""`mylocalai.llm.model_registry` 绂荤嚎鍗曟祴锛氬绾︺€佹牎楠屻€乫ail-soft銆佸瘑閽ヤ笉钀芥晱銆佸鍙戞巿鏉冦€?

涓轰粈涔堣繖鏍锋祴锛?
  - 涓€鍒囪鍐欓兘閲嶅畾鍚戝埌 `tempfile.TemporaryDirectory()`锛坄MYLOCALAI_MODELS_PATH` /
    `MYLOCALAI_MODEL_SECRETS_PATH` / `MYLOCALAI_PRIVACY_PREFERENCES_PATH`锛夛紝
    **缁濅笉纰扮湡瀹?data/**锛岃窇瀹屽嵆娓呯悊锛?
  - 鐜鍙橀噺鏄寜鎻愪緵鏂规垚缁勮瀵嗛挜鐨勶紝鐪熷疄 .env 鍙兘宸茬粡甯﹁繘鏉ワ紝鎵€浠ユ瘡涓敤渚嬪厛鎽樺共鍑€锛?
    鐢?`mock.patch.dict(os.environ)` 璐熻矗杩樺師锛岄伩鍏?鏈満纰板阀閰嶄簡瀵嗛挜"璁╂柇瑷€鏃剁孩鏃剁豢锛?
  - 鍞竴浼氬鍙戠殑鍏ュ彛 `available_models()` 涓€寰?monkeypatch `urllib.request.urlopen`锛?
    鏈巿鏉冪殑鐢ㄤ緥椤哄甫鏂█"涓€涓瓧鑺傞兘娌″彂鍑哄幓"銆?

杩愯锛堥」鐩牴鐩綍涓嬶級锛?
    .venv/Scripts/python.exe -X utf8 -m unittest tests.test_model_registry -v
"""

from __future__ import annotations

import copy
import json
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mylocalai.core.privacy import (  # noqa: E402
    DEFAULT_PREFERENCES,
    PrivacyAuthorizationError,
    save_preferences,
)
from mylocalai.llm import model_registry as registry  # noqa: E402

# 鐪熷疄 .env 閲岀殑鎻愪緵鏂圭浉鍏冲彉閲忥細閫愪釜鎽樻帀锛屼繚璇?鏉ユ簮 = env/stored/none"鐨勬柇瑷€鍙敱鏈敤渚嬪喅瀹?
_ENV_KEYS = (
    "LLM_PROVIDER", "LLM_FALLBACKS",
    "LONGCAT_API_KEY", "LONGCAT_MODEL", "LONGCAT_BASE_URL",
    "DEEPSEEK_API_KEY", "DEEPSEEK_MODEL", "DEEPSEEK_BASE_URL",
    "OPENAI_API_KEY", "OPENAI_MODEL", "OPENAI_BASE_URL",
)

_SECRET = "sk-example-4be5ra91"          # 鎺╃爜搴斾负 sk-鈥a91
_BAD_JSON = "{ 杩欎笉鏄?JSON"


class _FakeResponse:
    """urlopen() 鐨勫亣鍝嶅簲锛氬彧瑕?read() 涓庝笂涓嬫枃绠＄悊鍣ㄥ崗璁€?""

    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def read(self, _size: int | None = None) -> bytes:
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class RegistryTestCase(unittest.TestCase):
    """鍏叡澶瑰叿锛氫复鏃剁洰褰?+ 涓変釜璺緞鐜鍙橀噺 + 娓呯紦瀛樸€?""

    def setUp(self) -> None:
        self.tmp = TemporaryDirectory(prefix="model_registry_test_")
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
        self.addCleanup(env_patch.stop)          # stop 鏃舵暣浠界幆澧冨揩鐓ц繕鍘燂紙鍚鎽樻帀鐨勯敭锛?
        for name in _ENV_KEYS:
            os.environ.pop(name, None)
        registry.reset_cache()
        self.addCleanup(registry.reset_cache)

    # ---- 澶瑰叿宸ュ叿 ----
    def write_models(self, data) -> None:
        self.models_path.write_text(
            data if isinstance(data, str) else json.dumps(data, ensure_ascii=False),
            encoding="utf-8")

    def write_secrets(self, data) -> None:
        self.secrets_path.write_text(
            data if isinstance(data, str) else json.dumps(data, ensure_ascii=False),
            encoding="utf-8")

    def authorize(self, *pids: str) -> None:
        """鍐欏叆"鍏佽杩欎簺鎻愪緵鏂瑰鍙?鐨勯殣绉佸亸濂斤紙榛樿鏄叧鐨?鈫?403 鐨勬垚鍥狅級銆?""
        raw = copy.deepcopy(DEFAULT_PREFERENCES)
        raw["external_processing_enabled"] = True
        raw["external_processing_providers"] = list(pids)
        save_preferences(raw, self.prefs_path)

    def create_provider(self, pid: str = "acme", **overrides) -> dict:
        payload = {
            "display_name": "绀轰緥缃戝叧",
            "base_url": "https://api.example.com/v1",
            "protocol": "openai",
            "key_env": "EXAMPLE_API_KEY",
            "enabled": True,
        }
        payload.update(overrides)
        return registry.upsert_provider(pid, payload)

    def assert_raises_field(self, field: str, func, *args, **kwargs):
        """鏂█鎶?ModelRegistryError锛屼笖閿欒淇℃伅閲岀偣鍚嶄簡鍑洪棶棰樼殑瀛楁銆?""
        with self.assertRaises(registry.ModelRegistryError) as ctx:
            func(*args, **kwargs)
        self.assertIn(field, str(ctx.exception))
        return str(ctx.exception)


class BuiltinAndFailSoftTests(RegistryTestCase):
    """娌℃湁/鍧忔帀 data/models.json 鏃剁殑琛屼负锛氶€€鍥炲唴缃彁渚涙柟琛?+ 鍛婅 + 涓嶈鐩栧潖鏂囦欢銆?""

    def test_missing_file_falls_back_to_builtin_providers(self):
        view = registry.view()
        self.assertEqual([p["id"] for p in view["providers"]], ["longcat", "deepseek", "openai"])
        for provider in view["providers"]:
            self.assertTrue(provider["builtin"])
        self.assertEqual(view["active"]["provider"], "longcat")
        self.assertEqual(view["active"]["model"], "LongCat-2.5-Preview")
        self.assertFalse(self.models_path.exists(), "璇婚厤缃笉璇ラ『鎵嬪垱寤烘枃浠?)
        self.assertTrue(view["warnings"], "缂烘枃浠惰鐣欎竴鏉″憡璀︿緵椤甸潰灞曠ず")

    def test_builtin_default_catalog_is_providers_json_model(self):
        catalog = registry.default_model_views("deepseek")
        self.assertEqual([m["id"] for m in catalog], ["deepseek-chat"])
        self.assertIsNone(catalog[0]["context_window"])
        self.assertIsNone(catalog[0]["max_output_tokens"])
        self.assertEqual(catalog[0]["input_types"], ["text"])
        self.assertEqual(registry.default_model_views("acme"), [], "鑷畾涔夋彁渚涙柟娌℃湁鍑哄巶鐩綍")

    def test_bad_json_fails_soft_and_never_overwrites(self):
        self.write_models(_BAD_JSON)
        view = registry.view()
        self.assertEqual([p["id"] for p in view["providers"]], ["longcat", "deepseek", "openai"])
        self.assertTrue(any("璇诲彇澶辫触" in w for w in view["warnings"]))
        self.assertEqual(self.models_path.read_text(encoding="utf-8"), _BAD_JSON)

    def test_empty_file_fails_soft_and_never_overwrites(self):
        self.models_path.write_text("", encoding="utf-8")
        view = registry.view()
        self.assertEqual(len(view["providers"]), 3)
        self.assertTrue(view["warnings"])
        self.assertEqual(self.models_path.read_text(encoding="utf-8"), "")

    def test_schema_version_mismatch_fails_soft_and_never_overwrites(self):
        payload = {
            "schema_version": 2,
            "active": {"provider": "acme", "model": "acme-x"},
            "providers": {"acme": {"display_name": "绀轰緥", "base_url": "https://api.example.com/v1",
                                   "protocol": "openai", "key_env": "", "enabled": True,
                                   "models": []}},
        }
        self.write_models(payload)
        view = registry.view()
        self.assertEqual([p["id"] for p in view["providers"]], ["longcat", "deepseek", "openai"])
        self.assertTrue(any("schema_version" in w for w in view["warnings"]))
        self.assertEqual(json.loads(self.models_path.read_text(encoding="utf-8")), payload)

    def test_one_broken_provider_is_ignored_but_the_rest_survive(self):
        """鍗曟潯鍐欏潖涓嶈鎶婃暣浠介厤缃涪鎺夛細鐐瑰悕鍛婅 + 鍏朵綑鎻愪緵鏂圭収甯稿彲鐢ㄣ€?""
        payload = {
            "schema_version": 1,
            "active": {"provider": "good", "model": "good-x"},
            "providers": {
                "good": {"display_name": "濂界殑", "base_url": "https://api.good.test/v1",
                         "protocol": "openai", "key_env": "", "enabled": True,
                         "models": [{"id": "good-x", "input_types": ["text"]}]},
                "broken": {"display_name": "鍧忕殑", "base_url": "ftp://no-host",
                           "protocol": "openai", "key_env": "", "enabled": True, "models": []},
            },
        }
        self.write_models(payload)
        view = registry.view()
        ids = [p["id"] for p in view["providers"]]
        self.assertIn("good", ids)
        self.assertNotIn("broken", ids)
        self.assertTrue(any("broken" in w for w in view["warnings"]))
        self.assertEqual(view["active"]["provider"], "good")

    def test_active_provider_unknown_in_file_falls_back_with_warning(self):
        self.write_models({
            "schema_version": 1,
            "active": {"provider": "ghost", "model": None},
            "providers": {},
        })
        view = registry.view()
        self.assertEqual(view["active"]["provider"], "longcat")
        self.assertTrue(any("active.provider" in w for w in view["warnings"]))


class ViewContractTests(RegistryTestCase):
    """GET 杞借嵎鐨勫舰鐘讹紙瑙勬牸 搂3.1锛夛細鍓嶇涓庢帴鍙ｅ眰閮芥寜瀹冨彇瀛楁銆?""

    def test_view_exposes_frozen_contract(self):
        view = registry.view()
        for key in ("schema_version", "active", "runtime", "protocols", "input_types",
                    "reasoning_tiers", "retry_policies", "limits", "paths", "providers",
                    "warnings"):
            self.assertIn(key, view)
        self.assertEqual(view["schema_version"], registry.SCHEMA_VERSION)
        self.assertEqual(view["limits"]["max_providers"], 50)
        self.assertEqual(view["limits"]["max_models_per_provider"], 200)
        self.assertEqual([p["id"] for p in view["protocols"]],
                         list(registry.PROTOCOLS))
        self.assertEqual([p["runtime_supported"] for p in view["protocols"]],
                         [p in registry.RUNTIME_PROTOCOLS for p in registry.PROTOCOLS])
        self.assertEqual([t["id"] for t in view["reasoning_tiers"]],
                         list(registry.REASONING_TIERS))
        self.assertEqual([t["id"] for t in view["input_types"]], list(registry.INPUT_TYPES))
        self.assertNotIn("api_key", view["runtime"], "runtime 瀛愰泦涓嶅緱甯︽槑鏂囧瘑閽?)

    def test_view_retry_policies_and_paths_shape(self):
        """瑙勬牸 搂8.2锛氶噸璇曟。浣嶆竻鍗曚笌涓や唤閰嶇疆鏂囦欢鐨勭粷瀵硅矾寰勶紙绾瓧绗︿覆锛屼笉璇讳笉鍐欙級銆?""
        view = registry.view()
        self.assertEqual(registry.RETRY_POLICIES, ("default", "off", "aggressive"))
        self.assertEqual(view["retry_policies"], [
            {"id": "default", "label": "榛樿锛堜粎涓存椂閿欒锛?},
            {"id": "off", "label": "涓嶉噸璇?},
            {"id": "aggressive", "label": "鏇寸Н鏋侊紙鏈€澶?3 娆★級"},
        ])
        self.assertEqual(view["paths"], {"models": str(self.models_path),
                                         "secrets": str(self.secrets_path)})
        self.assertEqual(registry.registry_paths(), view["paths"])
        self.assertEqual(sorted(view["paths"]), ["models", "secrets"])
        self.assertFalse(self.models_path.exists(), "registry_paths() 鍙嫾瀛楃涓诧紝涓嶈鍒涘缓鏂囦欢")
        self.assertFalse(self.secrets_path.exists())

    def test_provider_view_fields_and_unknown_pid(self):
        self.create_provider()
        provider = registry.provider_view("acme")
        for key in ("id", "display_name", "base_url", "protocol", "protocol_runtime_supported",
                    "key_env", "api_key_set", "api_key_source", "api_key_masked", "enabled",
                    "builtin", "is_active", "models", "default_models", "retry"):
            self.assertIn(key, provider)
        self.assertFalse(provider["builtin"])
        self.assertTrue(provider["protocol_runtime_supported"])
        self.assertEqual(provider["retry"], {"policy": "default"})
        self.assertIsNone(registry.provider_view("nope"))

    def test_model_view_marks_active_model(self):
        self.create_provider()
        registry.upsert_model("acme", {"id": "acme-x"})
        registry.upsert_model("acme", {"id": "acme-y"})
        registry.set_active("acme", "acme-y")
        models = registry.provider_view("acme")["models"]
        self.assertEqual([(m["id"], m["is_active"]) for m in models],
                         [("acme-x", False), ("acme-y", True)])


class SecretTests(RegistryTestCase):
    """瀵嗛挜锛氬彧杩?model_secrets.json锛孏ET 瑙嗗浘鍙湁鎺╃爜銆?""

    def test_secret_round_trip_masks_and_never_leaks_plaintext(self):
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        status = registry.key_status("acme")
        self.assertEqual(status, {"set": True, "source": "stored", "masked": "sk-鈥a91"})
        self.assertTrue(self.secrets_path.exists())
        self.assertEqual(json.loads(self.secrets_path.read_text(encoding="utf-8"))["secrets"],
                         {"acme": _SECRET})
        # 鏄庢枃涓嶅緱鍑虹幇鍦ㄤ换浣曡鍥炬垨 models.json 閲?
        self.assertNotIn(_SECRET, json.dumps(registry.view(), ensure_ascii=False))
        self.assertNotIn(_SECRET, self.models_path.read_text(encoding="utf-8"))

    def test_env_var_wins_over_stored_secret(self):
        self.create_provider()
        registry.set_secret("acme", "stored-key-0000")
        with mock.patch.dict(os.environ, {"EXAMPLE_API_KEY": "env-key-1111"}):
            status = registry.key_status("acme")
        self.assertEqual(status["source"], "env")
        self.assertEqual(status["masked"], "env鈥?111")
        self.assertNotIn("stored", json.dumps(status))

    def test_short_key_uses_tail_only_mask(self):
        self.create_provider()
        registry.set_secret("acme", "abc123")     # 涓嶈冻 8 瀛楃 鈫?"鈥?灏鹃儴"
        self.assertEqual(registry.key_status("acme")["masked"], "鈥123")

    def test_empty_key_clears_stored_secret(self):
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        registry.set_secret("acme", "")
        self.assertEqual(registry.key_status("acme"), {"set": False, "source": "none", "masked": ""})
        self.assertNotIn("acme", json.loads(self.secrets_path.read_text(encoding="utf-8"))["secrets"])

    def test_upsert_provider_empty_api_key_does_not_clear_existing_secret(self):
        """鍙敼鏄剧ず鍚嶄笉璇ユ妸宸叉湁瀵嗛挜鎶规帀锛堟竻闄よ璧?PUT /secret 浼犵┖涓诧級銆?""
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        self.create_provider(display_name="鏀瑰悕鍚?, api_key="")
        self.assertEqual(registry.key_status("acme")["source"], "stored")

    def test_upsert_provider_with_api_key_writes_secret(self):
        provider = self.create_provider(api_key="inline-key-2222")
        self.assertTrue(provider["api_key_set"])
        self.assertEqual(provider["api_key_source"], "stored")
        self.assertEqual(provider["api_key_masked"], "inl鈥?222")

    def test_set_secret_unknown_provider_rejected(self):
        self.assert_raises_field("鏈煡鎻愪緵鏂?, registry.set_secret, "nope", _SECRET)

    def test_corrupt_secrets_file_fails_soft_without_key_in_warning(self):
        self.create_provider()
        self.write_secrets(_BAD_JSON)
        status = registry.key_status("acme")
        self.assertEqual(status["source"], "none")
        warns = registry.warnings()
        self.assertTrue(any("瀵嗛挜鏂囦欢" in w for w in warns))
        self.assertNotIn(_BAD_JSON, "".join(warns))
        self.assertEqual(self.secrets_path.read_text(encoding="utf-8"), _BAD_JSON)

    def test_writes_are_atomic_and_leave_no_temp_files(self):
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        registry.upsert_model("acme", {"id": "acme-x"})
        leftovers = [p.name for p in self.dir.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [], "鍘熷瓙鍐欎笉搴旂暀涓嬩复鏃舵枃浠?)

    def test_key_status_of_unknown_provider_is_none_source(self):
        self.assertEqual(registry.key_status("nope"), {"set": False, "source": "none", "masked": ""})


class ProviderValidationTests(RegistryTestCase):
    """瑙勬牸 搂2.2 鐨勬彁渚涙柟鏍￠獙锛岄€愭潯瀵瑰簲鐢ㄤ緥銆?""

    def test_provider_id_must_match_pattern(self):
        for bad in ("DeepSeek", "1abc", "ab-cd!", "a" * 33, ""):
            self.assert_raises_field("鎻愪緵鏂?ID", registry.upsert_provider, bad,
                                     {"base_url": "https://api.example.com/v1"})

    def test_provider_id_in_body_must_match_path(self):
        self.assert_raises_field("provider.id", registry.upsert_provider, "acme",
                                 {"id": "other", "base_url": "https://api.example.com/v1"})

    def test_base_url_rules(self):
        self.assert_raises_field("provider.base_url", registry.upsert_provider, "acme",
                                 {"base_url": "ftp://api.example.com"})
        self.assert_raises_field("provider.base_url", registry.upsert_provider, "acme",
                                 {"base_url": "https://"})
        self.assert_raises_field("provider.base_url", registry.upsert_provider, "acme",
                                 {"base_url": "https://api.example.com/" + "a" * 600})
        self.assert_raises_field("provider.base_url", registry.upsert_provider, "acme",
                                 {"base_url": ""})
        self.create_provider(base_url="http://127.0.0.1:11434/v1")   # 鍚堟硶锛氭湰鍦板湴鍧€
        self.assertEqual(registry.provider_view("acme")["base_url"], "http://127.0.0.1:11434/v1")

    def test_protocol_must_be_known(self):
        self.assert_raises_field("provider.protocol", registry.upsert_provider, "acme",
                                 {"base_url": "https://api.example.com/v1", "protocol": "grpc"})
        provider = self.create_provider(protocol="anthropic")
        self.assertFalse(provider["protocol_runtime_supported"])

    def test_key_env_rules(self):
        self.assert_raises_field("provider.key_env", registry.upsert_provider, "acme",
                                 {"base_url": "https://api.example.com/v1", "key_env": "example_key"})
        self.create_provider(key_env="")     # 鍏佽鐣欑┖锛堣〃绀轰笉璇荤幆澧冨彉閲忥級
        self.assertEqual(registry.provider_view("acme")["key_env"], "")

    def test_enabled_must_be_boolean(self):
        self.assert_raises_field("provider.enabled", registry.upsert_provider, "acme",
                                 {"base_url": "https://api.example.com/v1", "enabled": "yes"})

    def test_unknown_and_read_only_fields_are_rejected_by_name(self):
        self.assert_raises_field("provider.display_nam", registry.upsert_provider, "acme",
                                 {"base_url": "https://api.example.com/v1",
                                  "display_nam": "鎷奸敊鐨勫瓧娈靛悕"})
        # 2026-12-07 UX P2-12锛欸ET view 娲剧敓瀛楁锛坅pi_key_set 绛夛級鐜板湪**蹇界暐**
        # 鑰屼笉鏄?400鈥斺€?璇诲嚭鍐嶄繚瀛?鏄缃潰鏉跨殑鑷劧鐢ㄦ硶锛涙嫾閿欏瓧娈典粛鐒舵嫆缁濄€?
        result = registry.upsert_provider("acme",
                                          {"base_url": "https://api.example.com/v1",
                                           "api_key_set": True})
        self.assertEqual(result["id"], "acme")

    def test_provider_limit_enforced(self):
        # 鍐呯疆鐨勪笁瀹朵篃鍗犲悕棰濓細鍏堟寜"涓婇檺 - 宸叉湁鏁伴噺"琛ユ弧锛屽啀鍔犵 51 涓氨璇ヨ鎷?
        remaining = registry.LIMITS["max_providers"] - len(registry.view()["providers"])
        for index in range(remaining):
            self.create_provider(f"p{index:02d}")
        message = self.assert_raises_field("涓婇檺", registry.upsert_provider, "overflow",
                                           {"base_url": "https://api.example.com/v1"})
        self.assertIn("50", message)


class RetryPolicyTests(RegistryTestCase):
    """鎻愪緵鏂圭骇 `retry` 瀛楁锛堣鏍?搂8.1锛夛細缂虹渷涓嶅彉銆佸線杩斻€侀潪娉曠偣鍚嶆嫆缁濄€?""

    def test_missing_field_defaults_to_default_policy(self):
        """鏂板缓鐨勬彁渚涙柟锛堟病浼?retry锛夎惤鍦?default锛岀瓑浠蜂簬"娌跨敤 LLM_MAX_RETRIES"銆?""
        provider = self.create_provider()
        self.assertEqual(provider["retry"], {"policy": "default"})
        state = json.loads(self.models_path.read_text(encoding="utf-8"))
        self.assertEqual(state["schema_version"], 1, "鏂板瓧娈典笉璁?bump schema_version")
        self.assertEqual(state["providers"]["acme"]["retry"], {"policy": "default"})

    def test_old_file_without_retry_key_falls_back_to_default(self):
        """鑰佹枃浠讹紙娌℃湁 retry 閿級蹇呴』钀藉埌 default锛氬惁鍒欏崌绾у悗閲嶈瘯琛屼负浼氬彉銆?""
        self.write_models({
            "schema_version": 1,
            "active": {"provider": "legacy", "model": "legacy-x"},
            "providers": {"legacy": {
                "display_name": "鑰侀厤缃?, "base_url": "https://api.legacy.test/v1",
                "protocol": "openai", "key_env": "", "enabled": True,
                "models": [{"id": "legacy-x"}],
            }},
        })
        view = registry.view()
        legacy = [p for p in view["providers"] if p["id"] == "legacy"][0]
        self.assertEqual(legacy["retry"], {"policy": "default"})
        self.assertEqual(view["warnings"], [], "缂?retry 閿笉鏄棶棰橈紝涓嶈浜х敓鍛婅")
        # 鍐呯疆鎻愪緵鏂癸紙鏃犳枃浠舵椂锛夊悓鏍疯惤鍦?default
        self.assertEqual(registry.provider_view("deepseek")["retry"], {"policy": "default"})

    def test_retry_round_trip_through_file(self):
        for policy in registry.RETRY_POLICIES:
            provider = self.create_provider(retry={"policy": policy})
            self.assertEqual(provider["retry"], {"policy": policy})
            registry.reset_cache()
            self.assertEqual(registry.provider_view("acme")["retry"], {"policy": policy})
            state = json.loads(self.models_path.read_text(encoding="utf-8"))
            self.assertEqual(state["providers"]["acme"]["retry"], {"policy": policy})

    def test_retry_accepts_null_policy_as_default(self):
        provider = self.create_provider(retry={"policy": None})
        self.assertEqual(provider["retry"], {"policy": "default"})
        self.assertEqual(provider["retry"], registry._normalize_retry(None))

    def test_unknown_policy_and_extra_keys_are_rejected_by_name(self):
        self.assert_raises_field("provider.retry.policy", registry.upsert_provider, "acme",
                                 {"base_url": "https://api.example.com/v1",
                                  "retry": {"policy": "turbo"}})
        self.assert_raises_field("provider.retry.times", registry.upsert_provider, "acme",
                                 {"base_url": "https://api.example.com/v1",
                                  "retry": {"policy": "off", "times": 2}})
        self.assert_raises_field("provider.retry", registry.upsert_provider, "acme",
                                 {"base_url": "https://api.example.com/v1", "retry": "off"})

    def test_retry_max_retries_is_the_single_mapping(self):
        self.assertIsNone(registry.retry_max_retries("default"), "default 娌跨敤 get_max_retries()")
        self.assertEqual(registry.retry_max_retries("off"), 0)
        self.assertEqual(registry.retry_max_retries("aggressive"), 3)
        # 鏈煡/缂虹渷涓€寰嬫寜 default锛坒ail-soft锛氫笉璁よ瘑鐨勭瓥鐣ュ悕涓嶈璁╄皟鐢ㄩ摼鐐革級
        for odd in (None, "", "turbo", 3, True):
            self.assertIsNone(registry.retry_max_retries(odd), f"{odd!r} 搴斿洖钀藉埌 default")


class ModelValidationTests(RegistryTestCase):
    """瑙勬牸 搂2.2 鐨勬ā鍨嬫牎楠屻€?""

    def setUp(self) -> None:
        super().setUp()
        self.create_provider()

    def test_model_id_rules(self):
        self.assert_raises_field("model.id", registry.upsert_model, "acme", {"id": ""})
        self.assert_raises_field("model.id", registry.upsert_model, "acme", {"id": " deepseek-chat "})
        self.assert_raises_field("model.id", registry.upsert_model, "acme", {"id": "m" * 201})
        self.assert_raises_field("model.id", registry.upsert_model, "acme", {"id": 123})

    def test_context_window_rules(self):
        self.assert_raises_field("model.context_window", registry.upsert_model, "acme",
                                 {"id": "m", "context_window": 0})
        self.assert_raises_field("model.context_window", registry.upsert_model, "acme",
                                 {"id": "m", "context_window": 10_000_001})
        self.assert_raises_field("model.context_window", registry.upsert_model, "acme",
                                 {"id": "m", "context_window": "65536"})
        self.assert_raises_field("model.context_window", registry.upsert_model, "acme",
                                 {"id": "m", "context_window": True})

    def test_max_output_tokens_must_not_exceed_context_window(self):
        message = self.assert_raises_field("model.max_output_tokens", registry.upsert_model, "acme",
                                           {"id": "m", "context_window": 8192,
                                            "max_output_tokens": 8193})
        self.assertIn("context_window", message)
        model = registry.upsert_model("acme", {"id": "m", "context_window": 8192,
                                               "max_output_tokens": 8192})["models"][0]
        self.assertEqual(model["max_output_tokens"], 8192)   # 鐩哥瓑鏄厑璁哥殑
        self.assert_raises_field("model.max_output_tokens", registry.upsert_model, "acme",
                                 {"id": "m2", "max_output_tokens": 1_000_001})

    def test_input_types_rules(self):
        self.assert_raises_field("model.input_types", registry.upsert_model, "acme",
                                 {"id": "m", "input_types": ["audio"]})
        self.assert_raises_field("model.input_types", registry.upsert_model, "acme",
                                 {"id": "m", "input_types": []})
        self.assert_raises_field("model.input_types", registry.upsert_model, "acme",
                                 {"id": "m", "input_types": "text"})
        model = registry.upsert_model("acme", {"id": "m",
                                               "input_types": ["text", "text", "image"]})["models"][0]
        self.assertEqual(model["input_types"], ["text", "image"], "閲嶅鍕鹃€夎鍘婚噸")

    def test_reasoning_tiers_rules(self):
        self.assert_raises_field("reasoning.tiers[0].tier", registry.upsert_model, "acme",
                                 {"id": "m", "reasoning": {"tiers": [{"tier": "turbo"}]}})
        self.assert_raises_field("tier 閲嶅", registry.upsert_model, "acme",
                                 {"id": "m", "reasoning": {"tiers": [{"tier": "low"},
                                                                     {"tier": "low"}]}})
        self.assert_raises_field("reasoning.active_tier", registry.upsert_model, "acme",
                                 {"id": "m", "reasoning": {"enabled": True, "active_tier": "high",
                                                           "tiers": [{"tier": "low",
                                                                      "api_value": "low"}]}})
        self.assert_raises_field("reasoning.param", registry.upsert_model, "acme",
                                 {"id": "m", "reasoning": {"param": "2bad param"}})
        self.assert_raises_field("reasoning.tiers[0].api_value", registry.upsert_model, "acme",
                                 {"id": "m", "reasoning": {"tiers": [{"tier": "low",
                                                                      "api_value": "x" * 65}]}})

    def test_empty_tiers_force_reasoning_disabled(self):
        model = registry.upsert_model("acme", {
            "id": "m", "reasoning": {"enabled": True, "tiers": []}})["models"][0]
        self.assertFalse(model["reasoning"]["enabled"])
        self.assertEqual(model["reasoning"]["active_tier"], "off")

    def test_reasoning_round_trip_structure(self):
        model = registry.upsert_model("acme", {
            "id": "m",
            "reasoning": {"enabled": True, "param": "reasoning_effort", "active_tier": "low",
                          "tiers": [{"tier": "off", "api_value": None},
                                    {"tier": "low", "api_value": "low"}]}})["models"][0]
        self.assertEqual(model["reasoning"], {
            "enabled": True, "param": "reasoning_effort", "active_tier": "low",
            "tiers": [{"tier": "off", "api_value": None}, {"tier": "low", "api_value": "low"}]})

    def test_unknown_and_read_only_model_fields_are_rejected_by_name(self):
        self.assert_raises_field("model.contex_window", registry.upsert_model, "acme",
                                 {"id": "m", "contex_window": 8192})
        # 2026-12-07 UX P2-12: model view 的 is_active 等派生字段忽略（不再 400）。
        registry.upsert_model("acme", {"id": "m", "is_active": True})
        self.assertIn("m", [m["id"] for m in registry.provider_view("acme")["models"]])

    def test_duplicate_model_id_in_payload_list_rejected(self):
        self.assert_raises_field("閲嶅", registry.upsert_provider, "acme",
                                 {"base_url": "https://api.example.com/v1",
                                  "models": [{"id": "dup"}, {"id": "dup"}]})

    def test_upsert_model_unknown_provider_rejected(self):
        self.assert_raises_field("鏈煡鎻愪緵鏂?, registry.upsert_model, "nope", {"id": "m"})


class MutationTests(RegistryTestCase):
    """鍐欑洏寰€杩斻€佸唴缃笉鍙垹銆佹仮澶嶉粯璁ゃ€佺洰褰曞彉鏇村悗鐨?active 鑷唇銆?""

    def test_provider_and_model_round_trip_after_cache_reset(self):
        self.create_provider()
        registry.upsert_model("acme", {"id": "acme-x", "context_window": 65536,
                                       "max_output_tokens": 8192, "input_types": ["text", "image"]})
        registry.set_secret("acme", _SECRET)
        registry.set_active("acme", "acme-x")

        registry.reset_cache()
        state = json.loads(self.models_path.read_text(encoding="utf-8"))
        self.assertEqual(state["schema_version"], registry.SCHEMA_VERSION)
        self.assertEqual(state["active"], {"provider": "acme", "model": "acme-x"})
        provider = registry.provider_view("acme")
        self.assertEqual(provider["display_name"], "绀轰緥缃戝叧")
        self.assertEqual(provider["key_env"], "EXAMPLE_API_KEY")
        self.assertEqual(provider["models"][0]["context_window"], 65536)
        self.assertEqual(provider["models"][0]["input_types"], ["text", "image"])
        self.assertEqual(registry.active(), {"provider": "acme", "model": "acme-x"})
        self.assertEqual(registry.key_status("acme")["source"], "stored")
        self.assertEqual(registry.warnings(), [], "淇濆瓨鎴愬姛鍚庝笉璇ョ户缁姤閰嶇疆鍛婅")

    def test_builtin_provider_cannot_be_deleted(self):
        self.assert_raises_field("涓嶈兘鍒犻櫎", registry.delete_provider, "deepseek")
        self.assertIsNotNone(registry.provider_view("deepseek"))

    def test_builtin_provider_can_be_edited(self):
        provider = registry.upsert_provider("deepseek", {"display_name": "DeepSeek 瀹樻柟",
                                                         "base_url": "https://api.deepseek.com/v1"})
        self.assertEqual(provider["display_name"], "DeepSeek 瀹樻柟")
        self.assertTrue(provider["builtin"])

    def test_delete_unknown_provider_returns_false(self):
        self.assertFalse(registry.delete_provider("nope"))

    def test_delete_provider_removes_secret_and_resets_active(self):
        self.create_provider()
        registry.upsert_model("acme", {"id": "acme-x"})
        registry.set_secret("acme", _SECRET)
        registry.set_active("acme", "acme-x")
        self.assertTrue(registry.delete_provider("acme"))
        self.assertIsNone(registry.provider_view("acme"))
        self.assertEqual(registry.active(), {"provider": "longcat", "model": "LongCat-2.5-Preview"})
        self.assertNotIn("acme", json.loads(self.secrets_path.read_text(encoding="utf-8"))["secrets"])

    def test_restore_default_models_restores_builtin_catalog(self):
        self.create_provider()
        registry.upsert_model("acme", {"id": "acme-x"})
        self.assertTrue(registry.delete_model("deepseek", "deepseek-chat"))
        self.assertEqual(registry.provider_view("deepseek")["models"], [])
        restored = registry.restore_default_models("deepseek")
        self.assertEqual([m["id"] for m in restored], ["deepseek-chat"])
        self.assertEqual([m["id"] for m in registry.provider_view("deepseek")["models"]],
                         ["deepseek-chat"])
        self.assertEqual(registry.restore_default_models("acme"), [],
                         "鑷畾涔夋彁渚涙柟娌℃湁鍑哄巶鐩綍锛屾仮澶嶅嵆娓呯┖")
        self.assertEqual(registry.provider_view("acme")["models"], [])

    def test_restore_default_models_unknown_provider_rejected(self):
        self.assert_raises_field("鏈煡鎻愪緵鏂?, registry.restore_default_models, "nope")

    def test_delete_active_model_reconciles_active_model(self):
        self.create_provider()
        registry.upsert_model("acme", {"id": "acme-x"})
        registry.set_active("acme", "acme-x")
        self.assertTrue(registry.delete_model("acme", "acme-x"))
        self.assertEqual(registry.active(), {"provider": "acme", "model": None})
        self.assertFalse(registry.delete_model("acme", "acme-x"))

    def test_delete_model_unknown_provider_returns_false(self):
        self.assertFalse(registry.delete_model("nope", "m"))


class ReorderModelsTests(RegistryTestCase):
    """`reorder_models()`锛歰rder 蹇呴』涓庣幇鏈夌洰褰曞畬鍏ㄧ浉绛夛紙瑙勬牸 搂8.2锛夈€?""

    def setUp(self) -> None:
        super().setUp()
        self.create_provider()
        for model_id in ("m-a", "m-b", "m-c"):
            registry.upsert_model("acme", {"id": model_id})

    def catalog(self) -> list:
        return [m["id"] for m in registry.provider_view("acme")["models"]]

    def test_reorder_round_trip_persists_order(self):
        view = registry.reorder_models("acme", ["m-c", "m-a", "m-b"])
        self.assertEqual([m["id"] for m in view["models"]], ["m-c", "m-a", "m-b"])
        self.assertEqual(view["id"], "acme", "杩斿洖鐨勬槸 provider view锛屼笉鏄８鐩綍")
        self.assertIn("retry", view)
        registry.reset_cache()          # 缁曡繃缂撳瓨锛岀‘璁ょ湡鐨勫啓杩涗簡鏂囦欢
        self.assertEqual(self.catalog(), ["m-c", "m-a", "m-b"])

    def test_missing_id_is_rejected_by_name(self):
        message = self.assert_raises_field("m-b", registry.reorder_models, "acme",
                                           ["m-a", "m-c"])
        self.assertIn("缂哄皯", message)
        self.assertEqual(self.catalog(), ["m-a", "m-b", "m-c"], "鎷掔粷鏃朵笉寰楁敼鍔ㄧ洰褰?)

    def test_unknown_id_is_rejected_by_name(self):
        message = self.assert_raises_field("ghost", registry.reorder_models, "acme",
                                           ["m-a", "m-b", "m-c", "ghost"])
        self.assertIn("澶氬嚭", message)
        self.assertIn("涓嶄竴鑷?, message)
        self.assertEqual(self.catalog(), ["m-a", "m-b", "m-c"])

    def test_duplicate_id_is_rejected_by_name(self):
        message = self.assert_raises_field("閲嶅", registry.reorder_models, "acme",
                                           ["m-a", "m-a", "m-b"])
        self.assertIn("m-a", message)
        self.assertEqual(self.catalog(), ["m-a", "m-b", "m-c"])

    def test_order_shape_rules(self):
        self.assert_raises_field("order", registry.reorder_models, "acme", "m-a")
        self.assert_raises_field("order[1]", registry.reorder_models, "acme", ["m-a", 3])
        self.assert_raises_field("order[0]", registry.reorder_models, "acme", ["", "m-a"])
        self.assertEqual(self.catalog(), ["m-a", "m-b", "m-c"])

    def test_unknown_provider_is_rejected_by_name(self):
        self.assert_raises_field("鏈煡鎻愪緵鏂?, registry.reorder_models, "nope", [])

    def test_empty_catalog_accepts_empty_order(self):
        registry.delete_model("acme", "m-a")
        registry.delete_model("acme", "m-b")
        registry.delete_model("acme", "m-c")
        view = registry.reorder_models("acme", [])
        self.assertEqual(view["models"], [])


class ActiveAndRuntimeTests(RegistryTestCase):
    """褰撳墠閫夋嫨涓庤繍琛屾湡瑙ｆ瀽锛氱幆澧冨彉閲忎紭鍏堬紝妯″瀷鍙傛暟鍙栬嚜妯″瀷鐩綍銆?""

    def setUp(self) -> None:
        super().setUp()
        self.create_provider()
        registry.upsert_model("acme", {
            "id": "acme-x", "context_window": 128000, "max_output_tokens": 4096,
            "reasoning": {"enabled": True, "active_tier": "low",
                          "tiers": [{"tier": "off", "api_value": None},
                                    {"tier": "low", "api_value": "low"}]}})
        registry.set_secret("acme", _SECRET)
        registry.set_active("acme", "acme-x")

    def test_runtime_resolution_without_env(self):
        resolved = registry.runtime_resolution()
        self.assertEqual(resolved["provider"], "acme")
        self.assertEqual(resolved["model"], "acme-x")
        self.assertEqual(resolved["base_url"], "https://api.example.com/v1")
        self.assertEqual(resolved["api_key"], _SECRET)
        self.assertEqual(resolved["key_source"], "stored")
        self.assertEqual(resolved["protocol"], "openai")
        self.assertEqual(resolved["params"], {
            "context_window": 128000, "max_output_tokens": 4096,
            "reasoning": {"param": "reasoning_effort", "tier": "low", "api_value": "low"}})

    def test_env_var_wins_over_registry_active(self):
        with mock.patch.dict(os.environ, {"LLM_PROVIDER": "deepseek",
                                          "DEEPSEEK_MODEL": "deepseek-reasoner"}):
            resolved = registry.runtime_resolution()
        self.assertEqual(resolved["provider"], "deepseek")
        self.assertEqual(resolved["model"], "deepseek-reasoner")
        self.assertEqual(resolved["base_url"], "https://api.deepseek.com/v1")
        self.assertIsNone(resolved["params"]["reasoning"], "鍐呯疆妯″瀷鏈０鏄庢暟缁?鈫?涓嶅甫鎺ㄧ悊鍙傛暟")
        # 鐜鍙橀噺鍙奖鍝嶈繍琛屾湡瑙ｆ瀽锛屼笉璇ユ倓鎮勬敼鍐欐枃浠堕噷鐨勫綋鍓嶉€夋嫨
        self.assertEqual(registry.active(), {"provider": "acme", "model": "acme-x"})

    def test_runtime_env_overrides_base_url_and_key(self):
        with mock.patch.dict(os.environ, {"LLM_PROVIDER": "deepseek",
                                          "DEEPSEEK_BASE_URL": "https://proxy.example.com/v1",
                                          "DEEPSEEK_API_KEY": "env-deepseek-3333"}):
            resolved = registry.runtime_resolution()
        self.assertEqual(resolved["base_url"], "https://proxy.example.com/v1")
        self.assertEqual(resolved["api_key"], "env-deepseek-3333")
        self.assertEqual(resolved["key_source"], "env")

    def test_runtime_resolution_has_no_reasoning_when_disabled(self):
        registry.upsert_model("acme", {"id": "plain", "context_window": 8192})
        registry.set_active("acme", "plain")
        self.assertIsNone(registry.runtime_resolution()["params"]["reasoning"])

    def test_set_active_rejects_unknown_provider(self):
        self.assert_raises_field("鏈煡鎻愪緵鏂?, registry.set_active, "nope")

    def test_set_active_rejects_non_openai_protocol(self):
        self.create_provider("anthropic-gw", protocol="anthropic")
        message = self.assert_raises_field("杩愯鏈?, registry.set_active, "anthropic-gw")
        self.assertIn("anthropic", message)

    def test_set_active_without_model_leaves_model_unset_then_resolves(self):
        registry.set_active("deepseek")
        self.assertEqual(registry.active(), {"provider": "deepseek", "model": "deepseek-chat"})
        self.assertEqual(registry.provider_view("deepseek")["is_active"], True)


class DiscoverTests(RegistryTestCase):
    """`available_models()`锛氬厛鎺堟潈鍚庡鍙戯紝澶辫触涓€寰?error 闈炵┖涓嶆姏銆?""

    def test_unauthorized_provider_raises_and_sends_nothing(self):
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(PrivacyAuthorizationError):
                registry.available_models("acme")
        urlopen.assert_not_called()

    def test_missing_key_reports_error_without_any_request(self):
        self.create_provider()
        self.authorize("acme")
        with mock.patch("urllib.request.urlopen") as urlopen:
            result = registry.available_models("acme")
        urlopen.assert_not_called()
        self.assertEqual(result["models"], [])
        self.assertEqual(result["count"], 0)
        self.assertIn("瀵嗛挜", result["error"])

    def test_discover_parses_catalog_and_sends_bearer_header(self):
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        self.authorize("acme")
        captured: dict = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["auth"] = request.get_header("Authorization")
            captured["timeout"] = timeout
            return _FakeResponse(json.dumps({
                "object": "list",
                "data": [{"id": "acme-x", "owned_by": "acme"},
                         {"id": "acme-y", "owned_by": "acme"},
                         {"id": "acme-x", "owned_by": "acme"}],   # 閲嶅 ID 鍙暀涓€鏉?
            }).encode("utf-8"))

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            result = registry.available_models("acme", timeout_s=3)
        self.assertEqual(captured["url"], "https://api.example.com/v1/models")
        self.assertEqual(captured["auth"], f"Bearer {_SECRET}")
        self.assertEqual(captured["timeout"], 3.0)
        self.assertEqual(result["error"], "")
        self.assertEqual(result["models"],
                         [{"id": "acme-x", "owned_by": "acme"}, {"id": "acme-y", "owned_by": "acme"}])
        self.assertEqual(result["count"], 2)
        self.assertNotIn(_SECRET, json.dumps(result, ensure_ascii=False),
                         "鍙戠幇缁撴灉閲屼笉寰楀嚭鐜板瘑閽?)

    def test_discover_reports_upstream_500_without_raising(self):
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        self.authorize("acme")
        error = registry.urllib.error.HTTPError("https://api.example.com/v1/models", 500,
                                                "Internal Server Error", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=error):
            result = registry.available_models("acme")
        self.assertEqual(result["models"], [])
        self.assertEqual(result["count"], 0)
        self.assertIn("HTTP 500", result["error"])

    def test_discover_reports_network_failure_without_raising(self):
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        self.authorize("acme")
        error = registry.urllib.error.URLError("connection refused")
        with mock.patch("urllib.request.urlopen", side_effect=error):
            result = registry.available_models("acme")
        self.assertTrue(result["error"])
        self.assertEqual(result["count"], 0)

    def test_discover_reports_non_json_body_without_raising(self):
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        self.authorize("acme")
        with mock.patch("urllib.request.urlopen",
                        lambda request, timeout=None: _FakeResponse(b"<html>404</html>")):
            result = registry.available_models("acme")
        self.assertIn("JSON", result["error"])

    def test_discover_empty_catalog_is_reported_honestly(self):
        self.create_provider()
        registry.set_secret("acme", _SECRET)
        self.authorize("acme")
        with mock.patch("urllib.request.urlopen",
                        lambda request, timeout=None: _FakeResponse(b'{"data": []}')):
            result = registry.available_models("acme")
        self.assertEqual(result["error"], "")
        self.assertEqual(result["models"], [])
        self.assertEqual(result["count"], 0)

    def test_loopback_provider_needs_no_consent_and_no_key(self):
        """鏈湴鏈嶅姟锛坥llama 涔嬬被锛夋棦涓嶈鎺堟潈涔熶笉瑕佸瘑閽ワ細娌跨敤 core/privacy 鐨勬湰鍦板彛寰勩€?""
        self.create_provider(base_url="http://127.0.0.1:11434/v1")
        captured: dict = {}

        def fake_urlopen(request, timeout=None):
            captured["auth"] = request.get_header("Authorization")
            return _FakeResponse(b'{"data": [{"id": "llama3"}]}')

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            result = registry.available_models("acme")
        self.assertIsNone(captured["auth"])
        self.assertEqual([m["id"] for m in result["models"]], ["llama3"])

    def test_discover_unknown_provider_returns_error(self):
        with mock.patch("urllib.request.urlopen") as urlopen:
            result = registry.available_models("nope")
        urlopen.assert_not_called()
        self.assertIn("鏈煡鎻愪緵鏂?, result["error"])
        self.assertEqual(result["count"], 0)


class AdhocDiscoverTests(RegistryTestCase):
    """`available_models_adhoc()`锛氭湭淇濆瓨鎻愪緵鏂逛篃鑳藉彇妯″瀷锛屼絾绾緥涓庡凡淇濆瓨閭ｆ潯瀹屽叏涓€鑷淬€?""

    def test_unauthorized_provider_raises_and_sends_nothing(self):
        """闅愮鍋忓ソ榛樿鍏?鈫?403 鐨勬垚鍥狅紱鏂█涓€涓瓧鑺傞兘娌″彂鍑哄幓銆?""
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(PrivacyAuthorizationError):
                registry.available_models_adhoc("draft", "https://api.example.com/v1",
                                                api_key=_SECRET)
        urlopen.assert_not_called()

    def test_invalid_base_url_is_rejected_by_name_before_authorization(self):
        for bad in ("ftp://api.example.com", "https://", "", "https://bad host/v1"):
            with mock.patch("urllib.request.urlopen") as urlopen:
                self.assert_raises_field("base_url", registry.available_models_adhoc,
                                         "draft", bad, api_key=_SECRET)
            urlopen.assert_not_called()
        self.assert_raises_field("base_url", registry.available_models_adhoc,
                                 "draft", "https://api.example.com/" + "a" * 600,
                                 api_key=_SECRET)

    def test_missing_key_reports_error_without_any_request(self):
        self.authorize("draft")
        with mock.patch("urllib.request.urlopen") as urlopen:
            result = registry.available_models_adhoc("draft", "https://api.example.com/v1")
        urlopen.assert_not_called()
        self.assertEqual(result["provider"], "draft")
        self.assertEqual(result["base_url"], "https://api.example.com/v1")
        self.assertEqual(result["models"], [])
        self.assertEqual(result["count"], 0)
        self.assertIn("瀵嗛挜", result["error"])
        self.assertIn("draft", result["error"])

    def test_parses_catalog_and_never_writes(self):
        self.authorize("draft")
        captured: dict = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["auth"] = request.get_header("Authorization")
            captured["timeout"] = timeout
            return _FakeResponse(json.dumps({
                "object": "list",
                "data": [{"id": "m-one", "owned_by": "acme"},
                         {"id": "m-one", "owned_by": "acme"},   # 閲嶅 ID 鍙暀涓€鏉?
                         {"id": "m-two"}],
            }).encode("utf-8"))

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            result = registry.available_models_adhoc("draft", "https://api.example.com/v1/",
                                                     api_key=_SECRET, timeout_s=5)
        self.assertEqual(captured["url"], "https://api.example.com/v1/models",
                         "灏鹃儴鏂滄潬瑕佸綊涓€鍖栵紝鍚﹀垯鎷煎嚭 //models")
        self.assertEqual(captured["auth"], f"Bearer {_SECRET}")
        self.assertEqual(captured["timeout"], 5.0)
        self.assertEqual(result["error"], "")
        self.assertEqual(result["models"], [{"id": "m-one", "owned_by": "acme"},
                                            {"id": "m-two", "owned_by": ""}])
        self.assertEqual(result["count"], 2)
        self.assertNotIn(_SECRET, json.dumps(result, ensure_ascii=False))
        self.assertNotIn(_SECRET, json.dumps(registry.view(), ensure_ascii=False),
                         "鑽夌瀵嗛挜鍙繘 Authorization 澶达紝涓嶈惤鐩樹篃涓嶈繘瑙嗗浘")
        self.assertFalse(self.models_path.exists(), "鑾峰彇鍙敤妯″瀷涓嶅啓鐩?)
        self.assertFalse(self.secrets_path.exists(), "鑽夌瀵嗛挜涓嶈惤鐩?)

    def test_reports_upstream_failure_without_raising(self):
        self.authorize("draft")
        error = registry.urllib.error.HTTPError("https://api.example.com/v1/models", 401,
                                                "Unauthorized", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=error):
            result = registry.available_models_adhoc("draft", "https://api.example.com/v1",
                                                     api_key=_SECRET)
        self.assertEqual(result["models"], [])
        self.assertEqual(result["count"], 0)
        self.assertIn("HTTP 401", result["error"])
        self.assertIn("https://api.example.com/v1/models", result["error"])

    def test_reports_network_failure_and_non_json_body(self):
        self.authorize("draft")
        with mock.patch("urllib.request.urlopen",
                        side_effect=registry.urllib.error.URLError("connection refused")):
            result = registry.available_models_adhoc("draft", "https://api.example.com/v1",
                                                     api_key=_SECRET)
        self.assertIn("缃戠粶璇锋眰澶辫触", result["error"])
        self.assertEqual(result["count"], 0)
        with mock.patch("urllib.request.urlopen",
                        lambda request, timeout=None: _FakeResponse(b"<html>404</html>")):
            result = registry.available_models_adhoc("draft", "https://api.example.com/v1",
                                                     api_key=_SECRET)
        self.assertIn("JSON", result["error"])

    def test_empty_catalog_is_reported_honestly(self):
        self.authorize("draft")
        with mock.patch("urllib.request.urlopen",
                        lambda request, timeout=None: _FakeResponse(b'{"data": []}')):
            result = registry.available_models_adhoc("draft", "https://api.example.com/v1",
                                                     api_key=_SECRET)
        self.assertEqual(result["error"], "")
        self.assertEqual(result["models"], [])
        self.assertEqual(result["count"], 0)

    def test_loopback_draft_needs_no_consent_and_no_key(self):
        captured: dict = {}

        def fake_urlopen(request, timeout=None):
            captured["auth"] = request.get_header("Authorization")
            return _FakeResponse(b'{"data": [{"id": "llama3"}]}')

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            result = registry.available_models_adhoc("draft", "http://127.0.0.1:11434/v1")
        self.assertIsNone(captured["auth"])
        self.assertEqual([m["id"] for m in result["models"]], ["llama3"])
        self.assertEqual(result["error"], "")

    def test_authorization_key_is_the_caller_supplied_provider_name(self):
        """鏈巿鏉冪殑鍚嶅瓧涓嶈鍊?宸蹭繚瀛樼殑鍒殑鎻愪緵鏂?鐨勬巿鏉冭繃鍏炽€?""
        self.create_provider()                      # acme 宸蹭繚瀛?
        self.authorize("acme")
        with mock.patch("urllib.request.urlopen") as urlopen:
            with self.assertRaises(PrivacyAuthorizationError):
                registry.available_models_adhoc("another", "https://api.example.com/v1",
                                                api_key=_SECRET)
        urlopen.assert_not_called()

    def test_non_string_api_key_is_rejected_by_name(self):
        self.authorize("draft")
        with mock.patch("urllib.request.urlopen") as urlopen:
            self.assert_raises_field("api_key", registry.available_models_adhoc,
                                     "draft", "https://api.example.com/v1", api_key=123)
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
